"""Zendesk Support v2. Tickets are linked to an owned Vylkor record before status is disclosed."""
import asyncio
import os
import re
import weakref
from dataclasses import dataclass, field
from hashlib import sha256
from time import monotonic as _monotonic
from typing import Any

import httpx

from .common import ToolError, fingerprint, slot_time
from .first_contact import changes_to, receipt_html_proof, field_receipt_metadata, only_status_repair, service_solve, support_copy
from .mail import OPERATIONS_CC, ZendeskThread, action_proofs, customer_details, customer_profile, maps_link, workspace_links
from .schema import JSON

SECRET_NAMES = ("ZENDESK_SUBDOMAIN", "ZENDESK_OAUTH_CLIENT_ID", "ZENDESK_OAUTH_CLIENT_SECRET")
TICKET_SCOPE = "tickets:read tickets:write users:read users:write"
GROUP_SCOPE = "groups:read"
TOKEN_SECONDS = 86_400


@dataclass(repr=False)
class _Grant:
    credential_key: bytes
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    token: str = ""
    refresh_at: float = 0.0
    failed_attempts: int = 0
    last_error: str = ""
    denied: bool = False


class _UncertainWrite(ToolError):
    """The transport lost the provider response to a write."""


class ZendeskAccessUnavailable(ToolError):
    """The tenant explicitly refused access. Firestore remains the ticket system."""


def access_denied(response: httpx.Response) -> bool:
    if response.status_code in (401, 402, 403):
        return True
    return response.status_code in (400, 404, 410) and bool(re.search(
        r"trial.{0,35}(?:expired|ended)|(?:expired|ended).{0,35}trial", response.text[:2048], re.I))


def firestore_ticket(ticket_id: str) -> JSON:
    return {"ticketId": ticket_id, "provider": "Firestore", "ticketingMode": "FIRESTORE NATIVE",
            "confirmation": f"Firestore is managing service ticket {ticket_id}."}


class _RevisionConflict(ToolError):
    """Zendesk explicitly rejected an update before applying it."""


# Clients are short-lived per tool. Each worker's loop shares tickets and groups
# grants across requests. A different tenant or rotated client cannot reuse either.
_grants: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, _Grant]] = weakref.WeakKeyDictionary()

TRIGGER_TAG = {"TECHNICAL_SPECIALIST": "specialist-live-transfer", "HIGH_VALUE_REFUND": "refund-over-5000", "SAFETY_HAZARD": "safety-hazard",
               "CUSTOMER_ANGER": "high-anger", "MANUAL_REQUEST": "human-request"}
GROUP_TAG = {"TECHNICAL_SPECIALIST": "technical-specialist-priority-desk", "HIGH_VALUE_REFUND": "billing-refund-supervisor", "SAFETY_HAZARD": "safety-field-emergency-supervisor",
             "CUSTOMER_ANGER": "frontline-escalation-supervisor", "MANUAL_REQUEST": "frontline-escalation-supervisor"}


def enabled() -> bool:
    return all(os.getenv(name, "").strip() for name in SECRET_NAMES)


def numeric_id(value: Any) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        raise ToolError("Zendesk returned an invalid identifier. Reconcile the provider record.")
    return str(value)


class Zendesk:
    def __init__(self, client: httpx.AsyncClient):
        tenant, client_id, client_secret = (os.getenv(key, "").strip() for key in SECRET_NAMES)
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", tenant) or not client_id or not client_secret:
            raise ToolError("Configure the Zendesk tenant and confidential OAuth client in Secret Manager.")
        self.client = client
        self.tenant = tenant
        self.origin = f"https://{tenant}.zendesk.com"
        self.client_id = client_id
        self._client_secret = client_secret
        self._credential_key = sha256("\0".join((tenant, client_id, client_secret)).encode()).digest()

    def _grant(self, scope: str) -> _Grant:
        grants = _grants.setdefault(asyncio.get_running_loop(), {})
        grant = grants.get(scope)
        if grant is None or grant.credential_key != self._credential_key:
            grant = grants[scope] = _Grant(self._credential_key)
        return grant

    async def _exchange(self, scope: str) -> tuple[str, int]:
        try:
            response = await self.client.post(self.origin + "/oauth/tokens", json={
                "grant_type": "client_credentials", "client_id": self.client_id,
                "client_secret": self._client_secret, "scope": scope, "expires_in": TOKEN_SECONDS,
            }, follow_redirects=False)
        except httpx.RequestError:
            raise ToolError("Zendesk OAuth could not be reached.") from None
        if access_denied(response):
            raise ZendeskAccessUnavailable(f"Zendesk OAuth returned HTTP {response.status_code}. Firestore ticketing is active.")
        if not response.is_success:
            raise ToolError(f"Zendesk OAuth returned HTTP {response.status_code}. Check the client and allowed scopes.")
        try:
            data = response.json()
        except ValueError:
            raise ToolError("Zendesk OAuth returned an unreadable grant.") from None
        if not isinstance(data, dict):
            raise ToolError("Zendesk OAuth returned an invalid grant.")
        token = data.get("access_token")
        if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token) or
                str(data.get("token_type", "")).lower() != "bearer"):
            raise ToolError("Zendesk OAuth did not return a usable bearer grant.")
        ttl = data.get("expires_in")
        # Zendesk may omit expiry on older clients. Bound local reuse in that case.
        ttl = 300 if ttl is None else ttl
        if type(ttl) is not int or ttl <= 0:
            raise ToolError("Zendesk OAuth returned an invalid token lifetime.")
        lifetime = min(ttl, TOKEN_SECONDS)
        return token, lifetime

    async def _bearer(self, scope: str, grant: _Grant) -> str:
        previous_failures = grant.failed_attempts
        async with grant.lock:
            if grant.token and _monotonic() < grant.refresh_at:
                return grant.token
            if previous_failures != grant.failed_attempts:
                # Waiters share the current attempt's failure. A later request may retry.
                raise (ZendeskAccessUnavailable if grant.denied else ToolError)(grant.last_error)
            requested_at = _monotonic()
            try:
                token, lifetime = await self._exchange(scope)
            except ToolError as exc:
                grant.failed_attempts += 1
                grant.last_error = str(exc)
                grant.denied = isinstance(exc, ZendeskAccessUnavailable)
                raise
            grant.token = token
            grant.refresh_at = requested_at + lifetime - min(60, lifetime / 2)
            return token

    async def _request(self, method: str, path: str, *, body: JSON | None = None,
                       params: dict[str, str] | None = None, key: str | None = None, scope: str = TICKET_SCOPE) -> JSON:
        grant = self._grant(scope)
        for _ in range(2):
            token = await self._bearer(scope, grant)
            headers = {"Authorization": "Bearer " + token}
            if key:
                headers["Idempotency-Key"] = key
            try:
                r = await self.client.request(method, self.origin + "/api/v2/" + path, json=body, params=params,
                                              headers=headers, follow_redirects=False)
            except httpx.RequestError:
                error = _UncertainWrite if method in {"POST", "PUT"} else ToolError
                raise error("Zendesk connection interrupted. Reconcile any submitted ticket before retrying.") from None
            if r.status_code != 401:
                break
            # A late rejection for the old token cannot invalidate a newer grant.
            if grant.token == token:
                grant.token = ""
        if access_denied(r):
            raise ZendeskAccessUnavailable(f"Zendesk returned HTTP {r.status_code}. Firestore ticketing is active.")
        if r.status_code == 409 and method == "PUT":
            raise _RevisionConflict("Zendesk returned HTTP 409. The ticket changed during this update.")
        if not r.is_success:
            raise ToolError(f"Zendesk returned HTTP {r.status_code}. Check the provider record before retrying.")
        try:
            data = r.json()
        except ValueError:
            raise ToolError("Zendesk returned an unreadable receipt.") from None
        if not isinstance(data, dict):
            raise ToolError("Zendesk returned an invalid receipt.")
        return data

    async def verify_connection(self) -> None:
        user = (await self._request("GET", "users/me.json")).get("user") or {}
        numeric_id(user.get("id"))
        if user.get("role") not in {"agent", "admin"} or user.get("suspended") or user.get("active") is False:
            raise ToolError("Zendesk requires an active agent account.")
        count = (await self._request("GET", "tickets/count.json")).get("count") or {}
        if not isinstance(count.get("value"), int):
            raise ToolError("Zendesk ticket access could not be verified.")

    async def _ticket(self, ticket_id: str, reference: str) -> JSON:
        number = numeric_id(ticket_id)
        row = (await self._request("GET", f"tickets/{number}.json")).get("ticket") or {}
        if str(row.get("id")) != number or row.get("external_id") != reference:
            raise ToolError("Zendesk ticket linkage could not be verified.")
        return dict(row)

    def _receipt(self, row: JSON) -> JSON:
        number = numeric_id(row.get("id"))
        status = row.get("status")
        if status not in {"new", "open", "pending", "hold", "solved", "closed"}:
            raise ToolError("Zendesk ticket returned an unknown state.")
        return {"externalId": "ZD-" + number, "zendeskTicketId": number, "zendeskExternalId": row["external_id"],
                "zendeskTenant": self.tenant, "zendeskStatus": status, "zendeskPriority": row.get("priority"),
                "url": self.origin + "/agent/tickets/" + number, "customerUrl": self.origin + "/hc/requests/" + number,
                "proofAccess": "owner"}

    async def lookup(self, binding: JSON, email: str) -> JSON:
        if binding.get("zendeskTenant") != self.tenant:
            raise ToolError("The linked Zendesk tenant differs from the configured tenant.")
        row = await self._ticket(binding["zendeskTicketId"], binding["zendeskExternalId"])
        await self._verify_requester(row, email)
        return self._receipt(row)

    async def mail_thread(self, binding: JSON, email: str, reference: str) -> ZendeskThread:
        if binding.get("zendeskTenant") != self.tenant or not reference or binding.get("zendeskExternalId") != reference:
            raise ToolError("A verified Zendesk ticket is required before sending the customer email.")
        row = await self._ticket(binding["zendeskTicketId"], reference)
        await self._verify_requester(row, email)
        encoded = row.get("encoded_id")
        if not isinstance(encoded, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{3,79}", encoded):
            raise ToolError("Zendesk did not supply the email threading reference for this ticket.")
        return ZendeskThread(self.tenant, numeric_id(row["id"]), encoded)

    async def _verify_requester(self, row: JSON, email: str) -> None:
        requester = numeric_id(row.get("requester_id"))
        user = (await self._request("GET", f"users/{requester}.json")).get("user") or {}
        if (str(user.get("id")) != requester or not email or
                str(user.get("email", "")).casefold() != email.casefold()):
            raise ToolError("The current Zendesk requester does not match this customer.")

    async def _create(self, reference: str, ticket: JSON) -> JSON:
        try:
            created = (await self._request("POST", "tickets.json", body={"ticket": {**ticket, "external_id": reference}},
                                          key=fingerprint(reference, "zendesk-create"))).get("ticket") or {}
        except _UncertainWrite:
            # A lost acknowledgement may follow a successful write. Read back the stable
            # reference and require a unique candidate before linking it to any email.
            listed = await self._request("GET", "tickets.json", params={"external_id":reference, "per_page":"2"})
            matches = [t for t in listed.get("tickets", []) if t.get("external_id") == reference]
            if len(matches) != 1 or listed.get("next_page"):
                raise
            created = matches[0]
        return await self._ticket(numeric_id(created.get("id")), reference)

    async def _update(self, binding: JSON, fields: JSON, tags: list[str], email: str | None,
                      *, previous_requester: str | None = None, previous_group: int | None = None) -> JSON:
        if binding.get("zendeskTenant") != self.tenant:
            raise ToolError("The linked Zendesk tenant differs from the configured tenant.")
        number, reference = numeric_id(binding["zendeskTicketId"]), binding["zendeskExternalId"]
        for attempt in range(2):
            row = await self._ticket(number, reference)
            if previous_requester and numeric_id(row["requester_id"]) != previous_requester:
                raise ToolError("Requester changed during phone verification; operator review required.")
            if previous_group is not None and row.get("group_id") != previous_group:
                raise ToolError("Assigned group changed during phone verification; operator review required.")
            if email:
                await self._verify_requester(row, email)
            if not row.get("updated_at"):
                raise ToolError("Zendesk did not return the revision required for a safe ticket update.")
            try:
                await self._request("PUT", f"tickets/{number}.json", body={"ticket": {
                    **fields, "tags": sorted(set(row.get("tags", [])) | set(tags)),
                    "safe_update": True, "updated_stamp": row["updated_at"]}})
            except _RevisionConflict:
                # An operator or inbound email may have changed the ticket. Re-read the owned record and tags.
                if attempt:
                    raise
            else:
                break
        return await self._ticket(number, reference)

    def complaint_binding(self, context: JSON) -> JSON:
        proofs = action_proofs(context)
        return next((r for r in (context.get("_complaintZendesk"), proofs.get("sync_zendesk_complaint"),
                                 proofs.get("create_ticket")) if r and r.get("zendeskTicketId")), {})

    async def complaint(self, context: JSON, args: JSON, ticket_id: str) -> JSON:
        profile = customer_profile(context)
        details = customer_details(profile) + [("Directions", maps_link(profile)), ("Firestore ticket", ticket_id),
                  ("Appliance", args["appliance"]), ("Reported complaint", args["issue"]),
                  ("Specialist visit", "No appointment scheduled")]
        details.extend(workspace_links(args.get("documentUrl", ""), args.get("ledgerUrl", "")))
        row = await self._create(ticket_id, {"subject": f"Appliance complaint · {ticket_id}",
            "comment": {"body": "\n".join(f"{k}: {v}" for k, v in details), "public": False},
            "requester": {"name": profile["name"], "email": profile["email"]}, "priority": "normal",
            "tags": ["vylkor-desk", "service-complaint"]})
        await self._verify_requester(row, profile["email"])
        return self._receipt(row)

    async def booking(self, context: JSON, args: JSON) -> JSON:
        profile = customer_profile(context)
        proofs = action_proofs(context)
        ticket, calendar = proofs.get("create_ticket", {}), proofs.get("book_dispatch", {})
        doc = proofs.get("create_service_document") or {}
        tid = args["ticketId"]
        if ticket.get("ticketId") != tid or calendar.get("ticketId") != tid or calendar.get("slot") != args["slot"]:
            raise ToolError("Verified Firestore and Calendar receipts are required.")
        info = next(a["payload"]["arguments"] for a in context["actions"] if a["tool"] == "create_ticket")
        details = customer_details(profile) + [("Firestore ticket", tid), ("Directions", maps_link(profile)),
                  ("Appliance", info["appliance"]), ("Reported diagnosis", info["issue"]),
                  ("Scheduled visit", f"{slot_time(args['slot']):%d %B %Y at %I:%M %p IST}"),
                  ("Google Calendar event", calendar["htmlLink"])]
        details.extend(workspace_links(doc.get("url", ""), proofs.get("append_ledger", {}).get("url", "")))
        if public_calendar := proofs.get("publish_visit_reference", {}).get("url"):
            details.append(("Public Calendar event", public_calendar))
        note = {"body": "\n".join(f"{k}: {v}" for k, v in details), "public": False}
        previous = self.complaint_binding(context)
        if previous:
            if previous.get("zendeskExternalId") != tid:
                raise ToolError("The complaint ticket and booking must belong to the same Firestore record.")
            row = await self._update(previous, {"comment": note}, ["technical-specialist-visit"], profile["email"])
            if "technical-specialist-visit" not in row.get("tags", []):
                raise ToolError("The booking update on the original Zendesk complaint needs verification.")
        else:
            row = await self._create(tid, {"subject": f"Technical specialist visit · {tid}", "comment": note,
                "requester": {"name": profile["name"], "email": profile["email"]}, "priority": "normal",
                "tags": ["vylkor-desk", "technical-specialist-visit"]})
        await self._verify_requester(row, profile["email"])
        return self._receipt(row)

    async def reconcile_urgent_group(self, binding: JSON, case: JSON, email: str, receipt: JSON) -> JSON:
        """Undo only this verified email's reset of this urgent case to its default Zendesk group."""
        protected = {"state":"protected_external_edit"}
        waiting = {"state":"waiting_for_support_copy"}
        number = numeric_id(binding.get("zendeskTicketId"))
        reference = binding.get("zendeskExternalId", "")
        expected = numeric_id(binding.get("groupId"))
        proof = receipt.get("receiptHtmlSha256", "")
        if (binding.get("zendeskTenant") != self.tenant or binding.get("route") != case.get("route")
                or str(receipt.get("zendeskTicketId")) != number or receipt.get("delivery") != "accepted-by-gmail"
                or not receipt.get("messageId") or not re.fullmatch(r"[0-9a-f]{64}", proof)
                or not re.fullmatch(r"(?:ESC-[0-9A-F]{12}|VKT-[0-9A-F]{14})", reference)):
            return protected
        ticket = await self._ticket(number, reference)
        await self._verify_requester(ticket, email)
        if (ticket.get("status") in {"solved","closed"} or ticket.get("priority") != "urgent"
                or not {"vylkor-desk", GROUP_TAG[case["reason"]]} <= set(ticket.get("tags", []))):
            return protected
        audits = (await self._request("GET", f"tickets/{number}/audits.json",
                                      params={"sort_order":"desc","per_page":"100"})).get("audits", [])
        audits.sort(key=lambda a: (a["created_at"], int(a["id"])), reverse=True)
        def our_copy(audit: JSON) -> bool:
            if (audit.get("via") or {}).get("channel") != "email":
                return False
            comments = [e for e in audit.get("events", []) if e.get("type") == "Comment"]
            return (len(comments) == 1 and str(comments[0].get("author_id")) == str(audit.get("author_id"))
                    and case["reference"] in str(comments[0].get("body", ""))
                    and receipt_html_proof(str(comments[0].get("html_body", ""))) == proof)
        copy = next((audit for audit in audits if our_copy(audit)), None)
        if not copy:
            return waiting
        author = numeric_id(copy["author_id"])
        sender = (await self._request("GET", f"users/{author}.json")).get("user") or {}
        if str(sender.get("email", "")).casefold() != OPERATIONS_CC.casefold():
            return protected
        observed = {"state":"assigned", "supportCopyAuditId":str(copy["id"]), "groupId":expected}
        if str(ticket.get("group_id")) == expected:
            return observed
        change = next(((audit, event) for audit in audits for event in reversed(audit.get("events", []))
                       if event.get("field_name") == "group_id"), None)
        if not change:
            return protected
        audit, event = change
        actual = numeric_id(ticket.get("group_id"))
        if (audit["id"] != copy["id"] or event.get("type") != "Change" or event.get("via")
                or str(event.get("previous_value")) != expected or str(event.get("value")) != actual
                or not ticket.get("updated_at")):
            return protected
        default_group = (await self._request("GET", f"groups/{actual}.json", scope=GROUP_SCOPE)).get("group") or {}
        if default_group.get("default") is not True:
            return protected
        await self._request("PUT", f"tickets/{number}.json", body={"ticket":{
            "group_id":int(expected), "safe_update":True, "updated_stamp":ticket["updated_at"]}})
        checked = await self._ticket(number, reference)
        if str(checked.get("group_id")) != expected or checked.get("requester_id") != ticket.get("requester_id"):
            return protected
        return {**observed, "restored": True}

    async def _restore_pairing_group(self, row: JSON, group: int, email: str) -> JSON:
        """Restore only a group reset caused by our verified-requester update."""
        await self._verify_requester(row, email)
        if row.get("group_id") == group and row.get("priority") == "urgent":
            return row
        number = numeric_id(row["id"])
        audits = (await self._request("GET", f"tickets/{number}/audits.json",
                                      params={"sort_order": "desc", "per_page": "100"})).get("audits", [])
        changed = next(((a, e) for a in sorted(audits, key=lambda x: (x.get("created_at", ""), int(x["id"])), reverse=True)
                        for e in reversed(a.get("events", [])) if e.get("field_name") == "group_id"), None)
        if not changed:
            raise ToolError("The assigned Zendesk group needs operator review.")
        audit, change = changed
        verified_note = any(e.get("type") == "Comment" and not e.get("public") and
                            "Phone verification: Customer paired to this existing call." in str(e.get("body", ""))
                            for e in audit.get("events", []))
        reassigned = any(e.get("field_name") == "requester_id" and str(e.get("value")) == str(row["requester_id"])
                         for e in audit.get("events", []))
        if (not verified_note or not reassigned or (audit.get("via") or {}).get("channel") != "api"
                or str(change.get("previous_value")) != str(group) or str(change.get("value")) != str(row.get("group_id"))
                or not row.get("updated_at")):
            raise ToolError("Zendesk assignment changed outside the phone verification update. Operator review required.")
        await self._request("PUT", f"tickets/{number}.json", body={"ticket": {
            "group_id": group, "priority": "urgent", "safe_update": True, "updated_stamp": row["updated_at"]}})
        return await self._ticket(number, row["external_id"])

    async def bind_phone_customer(self, binding: JSON, case: JSON, context: JSON) -> JSON:
        profile = customer_profile(context)
        email = profile["email"]
        if binding.get("zendeskTenant") != self.tenant or binding.get("zendeskExternalId") != case["reference"]:
            raise ToolError("Anonymous Zendesk ticket differs from this phone case.")
        row = await self._ticket(binding["zendeskTicketId"], case["reference"])
        groups = (await self._request("GET", "groups/autocomplete.json", params={"name": case["route"]}, scope=GROUP_SCOPE)).get("groups", [])
        matches = [numeric_id(g.get("id")) for g in groups if g.get("name") == case["route"] and not g.get("deleted")]
        if matches != [str(binding.get("groupId"))] or not binding.get("routingVerified"):
            raise ToolError("The original phone handoff queue could not be verified.")
        group = int(matches[0])
        requester = numeric_id(row["requester_id"])
        original = (await self._request("GET", "users/" + requester + ".json"))["user"]
        if str(original.get("email", "")).casefold() != email.casefold():
            if row.get("group_id") != group:
                raise ToolError("Zendesk assignment changed before phone verification. Operator review required.")
            service_user = (await self._request("GET", "users/me.json"))["user"]
            if requester != numeric_id(service_user["id"]) or requester != numeric_id(row.get("submitter_id")):
                raise ToolError("The anonymous ticket has a different requester. Operator review required.")
            users = (await self._request("GET", "users/search.json", params={"query": email})).get("users", [])
            customer_matches = [u for u in users if str(u.get("email", "")).casefold() == email.casefold()]
            if len(customer_matches) > 1:
                raise ToolError("Ambiguous Zendesk requester; operator review required.")
            user = customer_matches[0] if customer_matches else (await self._request("POST", "users.json",
                body={"user": {"name": profile["name"], "email": email, "role": "end-user"}}))["user"]
            if str(user.get("email", "")).casefold() != email.casefold():
                raise ToolError("Zendesk user readback differs from the verified customer.")
            note = "\n".join(f"{label}: {value}" for label, value in
                             [("Phone verification", "Customer paired to this existing call."), *customer_details(profile), ("Directions", maps_link(profile))])
            row = await self._update(binding, {"requester_id": int(numeric_id(user["id"])), "priority": "urgent", "group_id": group,
                                     "comment": {"body": note, "public": False}}, ["verified-phone-requester"],
                                     None, previous_requester=requester, previous_group=group)
        await self._verify_requester(row, email)
        row = await self._restore_pairing_group(row, group, email)
        await self._verify_requester(row, email)
        if row.get("group_id") != group or row.get("priority") != "urgent":
            raise ToolError("Zendesk requester and group assignment need operator review.")
        return {**self._receipt(row), "requesterVerified": True, "routingVerified": True, "groupId": group}

    async def reconcile_first_contact(self, binding: JSON, customer_email: str, reference: str,
                                      expected_proof: JSON, *, dry_run: bool = False) -> JSON:
        return await self.reconcile_customer_receipt(binding, customer_email, reference, expected_proof, dry_run=dry_run)

    async def reconcile_customer_receipt(self, binding: JSON, customer_email: str, reference: str, expected_proof: JSON,
                                         *, field_visit: bool = False, dry_run: bool = False) -> JSON:
        """Restore only a verified service email's own reopening of its matching solve."""
        protected = {"state": "protected_external_edit"}
        waiting = {"state": "waiting_for_support_copy"}
        if (not customer_email or binding.get("zendeskTenant") != self.tenant or
                binding.get("zendeskExternalId") != reference or not re.fullmatch(r"VKT-[A-F0-9]{14}", reference) or
                expected_proof.get("delivery") != "accepted-by-gmail" or not expected_proof.get("messageId") or
                str(expected_proof.get("zendeskTicketId")) != str(binding.get("zendeskTicketId")) or
                not (expected_proof.get("rfcMessageIdSha256") or expected_proof.get("receiptHtmlSha256"))):
            return protected
        number = numeric_id(binding["zendeskTicketId"])
        row = await self._ticket(number, reference)
        requester = numeric_id(row.get("requester_id"))
        user = (await self._request("GET", "users/" + requester + ".json")).get("user") or {}
        if (str(user.get("id")) != requester or str(user.get("email", "")).casefold() != customer_email.casefold() or
                not ({"vylkor-desk","vylkor-field-completed"} if field_visit else {"first-contact-fix", "vylkor-desk", "service-call-completed"}) <= set(row.get("tags") or [])):
            return protected
        actor = (await self._request("GET", "users/me.json")).get("user") or {}
        if actor.get("role") not in {"agent", "admin"}:
            return protected
        integration_id = numeric_id(actor.get("id"))
        page = await self._request("GET", f"tickets/{number}/audits.json", params={"sort_order": "desc", "page[size]": "100"})
        # Only the latest business writes can qualify. Never walk older pages to justify overwriting a newer edit.
        audits = sorted((a for a in page.get("audits", []) if any(e.get("type") not in
                        {"Notification", "NotificationWithCcs"} for e in a.get("events", []))),
                        key=lambda a: (str(a.get("created_at", "")), int(numeric_id(a.get("id")))), reverse=True)
        if not audits:
            return waiting
        if any(str(a.get("ticket_id")) != number for a in audits):
            return protected
        if field_visit:
            audits = [a for a in audits if not field_receipt_metadata(a)]
        solve = next((i for i, a in enumerate(audits) if service_solve(a, reference, integration_id, field_visit=field_visit)), None)
        if solve is None:
            return protected
        if solve == 0:
            return waiting if row.get("status") == "solved" else protected
        if solve > 2:
            return protected
        copy = audits[solve - 1]
        if not support_copy(copy, reference, expected_proof, field_visit=field_visit):
            return protected
        sender_id = numeric_id(copy.get("author_id"))
        sender = (await self._request("GET", "users/" + sender_id + ".json")).get("user") or {}
        if str(sender.get("id")) != sender_id or str(sender.get("email", "")).casefold() != OPERATIONS_CC.casefold():
            return protected
        if solve == 2 and not only_status_repair(audits[0], integration_id):
            return protected
        receipt = {"zendeskTicketId": number, "supportCopyAuditId": str(copy["id"])}
        if row.get("status") == "solved":
            return {"state": "solved", **receipt}
        if solve != 1 or row.get("status") != "open" or not changes_to(copy, "solved", "open") or not row.get("updated_at"):
            return protected
        if dry_run:
            return {"state": "would_restore", **receipt}
        # A conflict must restart the entire audit check. Never replay the PUT against a newer timestamp.
        await self._request("PUT", f"tickets/{number}.json", body={"ticket": {
            "status": "solved", "safe_update": True, "updated_stamp": row["updated_at"]}})
        readback = await self._ticket(number, reference)
        if readback.get("status") != "solved" or str(readback.get("requester_id")) != requester:
            return protected
        return {"state": "solved", **receipt}

    async def close_call(self, case: JSON, context: JSON) -> JSON:
        profile = customer_profile(context)
        ref = case["reference"]
        prior = next((d["data"] for d in case["dispatches"] if d.get("name") == "ticket"
                      and (d.get("data") or {}).get("zendeskTicketId")), None) or self.complaint_binding(context)
        tags = ["vylkor-desk", "service-call-completed"]
        fields: JSON = {"comment": {"body": case["outcome"] + " · " + ref, "public": False}}
        if context.get("_fixed"):
            fields["status"] = "solved"
            tags.append("first-contact-fix")
        if prior:
            row = await self._update(prior, fields, tags, profile["email"])
        else:
            row = await self._create(ref, {**fields, "subject": case["outcome"] + " · " + ref, "tags": tags,
                "requester": {"name": profile["name"], "email": profile["email"]}, "priority": "normal"})
        await self._verify_requester(row, profile["email"])
        return {**self._receipt(row), "routingVerified": set(tags) <= set(row.get("tags", []))}

    async def escalate(self, case: JSON, context: JSON) -> JSON:
        ref, reason, route = case["reference"], case["reason"], case["route"]
        try:
            groups = (await self._request("GET", "groups/autocomplete.json", params={"name": route}, scope=GROUP_SCOPE)).get("groups", [])
        except ToolError:
            # Keep the urgent ticket and report that the group assignment requires attention.
            groups = []
        group_ids = [numeric_id(g.get("id")) for g in groups if g.get("name") == route and not g.get("deleted")]
        group = int(group_ids[0]) if len(group_ids) == 1 else None
        assignment = {"group_id": group} if group is not None else {}
        trigger_tag = TRIGGER_TAG[reason]
        if reason == "HIGH_VALUE_REFUND":
            trigger_tag = f"refund-over-{context.get('_refundThreshold', 5000)}"
        tags = ["vylkor-desk", trigger_tag, GROUP_TAG[reason]]
        profile = context.get("customerProfile") or {}
        verified_email = profile.get("email") if context.get("customerUid") and profile.get("uid") == context["customerUid"] else None
        details = [("Escalation", ref), ("Route", route), ("Trigger", reason)]
        if verified_email:
            details.extend(customer_details(profile))
            if profile.get("location") or profile.get("address"):
                details.append(("Directions", maps_link(profile)))
        elif context.get("_phoneCallback"):
            details.append(("Incoming callback number (unpaired caller)", context["_phoneCallback"]))
        proofs = action_proofs(context)
        for tool, label, field_name in (("create_ticket", "Firestore ticket", "ticketId"), ("book_dispatch", "Visit time", "slot"),
                                        ("publish_visit_reference", "Public Calendar event", "url"),
                                        ("create_service_document", "Service summary", "url"), ("append_ledger", "Service ledger", "url"),
                                        ("generate_slides", "Weekly operations", "url")):
            if value := proofs.get(tool, {}).get(field_name):
                details.append((label, value))
        recent = [str(t.get("speaker", "")) + ": " + str(t.get("text", "")) for t in context.get("transcript", []) if t.get("speaker") in {"agent", "caller", "supervisor"}]
        details.extend((d["name"].replace("_", " ").title(), str((d.get("data") or {}).get("url") or d["externalId"]))
                       for d in case["dispatches"] if d.get("success") and d["name"] in {"ticket", "document", "ledger"})
        note = "\n".join([*(f"{k}: {v}" for k, v in details), *recent])[:60000]
        previous = next(((item.get("data") or {}) for item in reversed(case["dispatches"])
                         if item.get("name") == "zendesk" and (item.get("data") or {}).get("zendeskTicketId")), None)
        if not previous and not case.get("independent"):
            previous = next((a["payload"]["result"] for a in context.get("actions", [])
                             if a.get("tool") == "sync_zendesk_booking" and a.get("success")), None)
        if not previous and not case.get("independent"):
            previous = self.complaint_binding(context)
            if not previous:
                previous = next((d["data"] for d in case["dispatches"] if d.get("name") == "ticket" and (d.get("data") or {}).get("zendeskTicketId")), None)
        if previous:
            row = await self._update(previous, {"priority": "urgent", **assignment, "comment": {"body": note, "public": False}},
                                     tags, verified_email)
        else:
            if any(x.get("name") == "zendesk" and x.get("reason") != reason for x in case["dispatches"]):
                raise ToolError("A prior Zendesk escalation needs reconciliation before another ticket can be submitted.")
            ticket: JSON = {"subject": f"Urgent handoff · {ref}", "comment": {"body": note, "public": False},
                            "priority": "urgent", **assignment, "tags": tags}
            if verified_email:
                ticket["requester"] = {"name": profile["name"], "email": verified_email}
            row = await self._create(ref, ticket)
        if verified_email:
            await self._verify_requester(row, verified_email)
        verified = (group is not None and row.get("group_id") == group and row.get("priority") == "urgent"
                    and set(tags) <= set(row.get("tags", [])))
        return {**self._receipt(row), "route": route, "groupId": row.get("group_id"), "triggerTag": trigger_tag,
                "routingVerified": verified}
