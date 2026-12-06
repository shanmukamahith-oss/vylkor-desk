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
from .http import required_id
from .mail import maps_link, service_address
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


# Clients are short-lived per tool. Each worker's loop shares tickets and groups
# grants across requests. A different tenant or rotated client cannot reuse either.
_grants: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, _Grant]] = weakref.WeakKeyDictionary()

TRIGGER_TAG = {"HIGH_VALUE_REFUND": "refund-over-5000", "SAFETY_HAZARD": "safety-hazard",
               "CUSTOMER_ANGER": "high-anger", "MANUAL_REQUEST": "human-request"}
GROUP_TAG = {"HIGH_VALUE_REFUND": "billing-refund-supervisor", "SAFETY_HAZARD": "safety-field-emergency-supervisor",
             "CUSTOMER_ANGER": "frontline-escalation-supervisor", "MANUAL_REQUEST": "frontline-escalation-supervisor"}


def enabled() -> bool:
    return all(os.getenv(name, "").strip() for name in SECRET_NAMES)


def numeric_id(value: Any) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        raise ToolError("Zendesk returned an invalid identifier. Reconcile the provider record.")
    return str(value)


def owned_profile(context: JSON) -> JSON:
    profile = context.get("customerProfile") or {}
    if not context.get("customerUid") or profile.get("uid") != context["customerUid"] or not profile.get("email"):
        raise ToolError("A verified customer profile is required to create a customer Zendesk ticket.")
    return profile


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
                raise ToolError(grant.last_error)
            requested_at = _monotonic()
            try:
                token, lifetime = await self._exchange(scope)
            except ToolError as exc:
                grant.failed_attempts += 1
                grant.last_error = str(exc)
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
                raise ToolError("Zendesk connection interrupted. Reconcile any submitted ticket before retrying.") from None
            if r.status_code != 401:
                break
            # A late rejection for the old token cannot invalidate a newer grant.
            if grant.token == token:
                grant.token = ""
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

    async def _verify_requester(self, row: JSON, email: str) -> None:
        requester = numeric_id(row.get("requester_id"))
        user = (await self._request("GET", f"users/{requester}.json")).get("user") or {}
        if (str(user.get("id")) != requester or not email or
                str(user.get("email", "")).casefold() != email.casefold()):
            raise ToolError("The current Zendesk requester does not match this customer.")

    async def _create(self, reference: str, ticket: JSON) -> JSON:
        created = (await self._request("POST", "tickets.json", body={"ticket": {**ticket, "external_id": reference}},
                                      key=fingerprint(reference, "zendesk-create"))).get("ticket") or {}
        return await self._ticket(numeric_id(created.get("id")), reference)

    async def booking(self, context: JSON, args: JSON) -> JSON:
        profile = owned_profile(context)
        proofs = {action["tool"]: action["payload"]["result"] for action in context["actions"] if action.get("success")}
        ticket = proofs.get("create_ticket") or {}
        calendar = proofs.get("book_dispatch") or {}
        doc = proofs.get("create_service_document") or {}
        tid = args["ticketId"]
        if (ticket.get("ticketId") != tid or calendar.get("ticketId") != tid or calendar.get("slot") != args["slot"]
                or not doc.get("url")):
            raise ToolError("Verified Firestore, Calendar and service document receipts are required.")
        info = next(a["payload"]["arguments"] for a in context["actions"] if a["tool"] == "create_ticket")
        ledger = (proofs.get("append_ledger") or {}).get("url") or f"https://docs.google.com/spreadsheets/d/{required_id('GOOGLE_SHEET_ID')}/edit"
        note = "\n".join([f"Firestore ticket: {tid}", f"Customer: {profile['name']}", f"Phone (saved profile): {profile['phone']}",
            f"Service address: {service_address(profile)}", f"Directions: {maps_link(profile)}", f"Appliance: {info['appliance']}",
            f"Reported diagnosis: {info['issue']}", f"Scheduled visit: {slot_time(args['slot']):%d %B %Y at %I:%M %p IST}",
            f"Service summary: {doc['url']}", f"Service ledger: {ledger}"])
        row = await self._create(tid, {"subject": f"Technical specialist visit · {tid}", "comment": {"body": note, "public": False},
            "requester": {"name": profile["name"], "email": profile["email"]}, "priority": "normal",
            "tags": ["vylkor-desk", "technical-specialist-visit"]})
        await self._verify_requester(row, profile["email"])
        return self._receipt(row)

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
        tags = ["vylkor-desk", TRIGGER_TAG[reason], GROUP_TAG[reason]]
        recent = [str(item.get("text", ""))[:500] for item in context.get("transcript", []) if item.get("speaker") == "caller"]
        note = "\n".join([f"Escalation: {ref}", f"Route: {route}", f"Trigger: {reason}", *recent[-3:]])
        previous = next(((item.get("data") or {}) for item in reversed(case["dispatches"])
                         if item.get("name") == "zendesk" and (item.get("data") or {}).get("zendeskTicketId")), None)
        if not previous:
            previous = next((a["payload"]["result"] for a in context.get("actions", [])
                             if a.get("tool") == "sync_zendesk_booking" and a.get("success")), None)
        if previous:
            if previous.get("zendeskTenant") != self.tenant:
                raise ToolError("The existing Zendesk ticket belongs to another configured tenant.")
            old = await self._ticket(previous["zendeskTicketId"], previous["zendeskExternalId"])
            profile = context.get("customerProfile") or {}
            if profile.get("email") and profile.get("uid") == context.get("customerUid") and context.get("customerUid"):
                await self._verify_requester(old, profile["email"])
            number = numeric_id(old["id"])
            if not old.get("updated_at"):
                raise ToolError("Zendesk did not return a revision timestamp for a safe update.")
            await self._request("PUT", f"tickets/{number}.json", body={"ticket": {
                "priority": "urgent", **assignment, "comment": {"body": note, "public": False},
                "tags": sorted(set(old.get("tags", [])) | set(tags)), "safe_update": True, "updated_stamp": old["updated_at"]}})
            row = await self._ticket(number, previous["zendeskExternalId"])
        else:
            if any(x.get("name") == "zendesk" and x.get("reason") != reason for x in case["dispatches"]):
                raise ToolError("A prior Zendesk escalation needs reconciliation before another ticket can be submitted.")
            ticket: JSON = {"subject": f"Urgent handoff · {ref}", "comment": {"body": note, "public": False},
                            "priority": "urgent", **assignment, "tags": tags}
            profile = context.get("customerProfile") or {}
            if profile.get("email") and profile.get("uid") == context.get("customerUid") and context.get("customerUid"):
                ticket["requester"] = {"name": profile["name"], "email": profile["email"]}
            row = await self._create(ref, ticket)
        verified = (group is not None and row.get("group_id") == group and row.get("priority") == "urgent"
                    and set(tags) <= set(row.get("tags", [])))
        return {**self._receipt(row), "route": route, "groupId": row.get("group_id"), "triggerTag": TRIGGER_TAG[reason],
                "routingVerified": verified}
