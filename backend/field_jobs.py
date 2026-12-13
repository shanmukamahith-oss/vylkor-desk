"""Ownership-bound field visits, customer completion codes and service invoices."""
from __future__ import annotations

import asyncio
from decimal import Decimal
import hmac
from hashlib import sha256
import os
import re
import secrets
import time
from typing import TYPE_CHECKING, Literal

from fastapi import HTTPException
import httpx
from pydantic import Field
from vylkor_mcp.common import ToolError
from vylkor_mcp.http import Gateway, path_id, required_id
from vylkor_mcp.mail import action_proofs, maps_link, workspace_links
from vylkor_mcp.live import LiveTools
from vylkor_mcp.zendesk import Zendesk, ZendeskAccessUnavailable, enabled
from . import field_mail, staff_updates
from .customer_auth import Input, key
from .field_data import doc_read, effect, role_for
from .storage import Doc, Store, now

if TYPE_CHECKING:
    from .service import Desk

STEPS = ("Assigned", "En Route", "Arrived", "Diagnosing", "Resolved")


class Progress(Input):
    status: Literal["Assigned", "En Route", "Arrived", "Diagnosing", "Resolved"]
    otp: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    partsCost: Decimal | None = Field(default=None, ge=0, le=10000000, decimal_places=2, allow_inf_nan=False)
    serviceCost: Decimal | None = Field(default=None, ge=0, le=10000000, decimal_places=2, allow_inf_nan=False)


def otp(row: Doc) -> str:
    parts = [row["reference"], row["customerUid"], row["_otpSalt"]]
    value = int.from_bytes(hmac.digest(key(), "|".join(parts).encode(), "sha256")[:8], "big")
    return str(value % 10000).zfill(4)


def verify_reference(ref: str) -> None:
    if not re.fullmatch(r"VD-[A-Z0-9-]{5,48}", ref):
        raise HTTPException(404, "Visit unavailable.")


def valid(row: Doc) -> bool:
    return bool(row.get("customerUid") and row.get("reference") and not row.get("_qaArchived"))


async def contacts(store: Store, row: Doc) -> Doc:
    if row.get("customerName") and row.get("phone") and row.get("email"):
        return {k: row.get(k,"") for k in ("customerName","phone","mapsUrl","email","issue")}
    try:
        session = await store.get(row["sessionId"])
    except KeyError:
        return {}
    if session.get("customerUid") != row["customerUid"]:
        return {}
    profile = session.get("customerProfile") or {}
    if profile.get("uid") != row["customerUid"]:
        return {}
    ticket = await doc_read(store, "tickets", row.get("ticketId", ""))
    if ticket and (ticket.get("customerUid") != row["customerUid"] or ticket.get("sessionId") != row["sessionId"]):
        return {}
    return {"customerName": profile.get("name", ""), "phone": profile.get("phone",""),
            "email": profile.get("email",""), "mapsUrl": maps_link(profile), "issue": ticket.get("issue","")}


def view(row: Doc, customer: bool) -> Doc:
    result = {k: row.get(k, "") for k in ("reference","ticketId","slot","customerName","phone","mapsUrl","appliance",
                                            "issue","technicianEmail","partsCost","serviceCost","updatedAt","receiptStatus")}
    if row.get("iotDevice"):
        result["iotDevice"] = row["iotDevice"]
    for key in ("partsCost","serviceCost"):
        if row.get(key) not in (None,""):
            result[key] = float(row[key])
        else:
            result.pop(key,None)
    result["status"] = row.get("jobStatus", "Unassigned")
    if customer and row.get("_otpSalt") and row.get("jobStatus") != "Resolved":
        result["completionOtp"] = otp(row)
    return result


async def views(store: Store, items: list[Doc], customer: bool = False) -> Doc:
    gate = asyncio.Semaphore(8)
    async def enrich(row: Doc) -> Doc:
        async with gate:
            return view({**row, **await contacts(store, row)}, customer)
    ordered = sorted((r for r in items if valid(r)), key=lambda r: r.get("updatedAt", ""), reverse=True)
    return {"items": list(await asyncio.gather(*(enrich(row) for row in ordered)))}


async def assign(store: Store, ref: str, email: str) -> Doc:
    verify_reference(ref)
    email = email.casefold()
    if await role_for(store,email) not in {"technician","supervisor","admin"}:
        raise HTTPException(422, "Assign a registered technician or supervisor.")
    initial = await doc_read(store, "bookings", ref)
    if not valid(initial):
        raise HTTPException(404, "Visit unavailable.")
    details = await contacts(store, initial)
    if not details.get("email") or not details.get("phone"):
        raise HTTPException(409, "The visit has no verified service contact.")
    salt = secrets.token_urlsafe(32)
    def claim(row: Doc) -> None:
        if not valid(row) or row.get("customerUid") != initial["customerUid"]:
            raise HTTPException(404, "Visit unavailable.")
        if row.get("jobStatus") == "Resolved":
            raise HTTPException(409, "This visit has been closed.")
        if row.get("technicianEmail") == email:
            return
        status = row.get("jobStatus") or "Assigned"
        row.update(details, technicianEmail=email, jobStatus=status, status=status, updatedAt=now(),
                   latestUpdate="Technician assigned.", assignmentVersion=row.get("assignmentVersion", 0)+1, _otpSalt=salt, _otpFailures=0, _otpLockedUntil=0)
    row = await store.resource("bookings", ref, claim)
    context = await store.get(row["sessionId"])
    await staff_updates.deliver(store, context, row["ticketId"], ref, "Supervisor", row["jobStatus"],
                               "A technician has been assigned to your service visit.", "assignment-" + str(row.get("assignmentVersion", 0)))
    return view(row, False)


def cost(value: Decimal | None) -> str:
    return format((value or Decimal(0)).quantize(Decimal(".01")), "f")


async def progress(desk: Desk, ref: str, email: str, body: Progress) -> Doc:
    verify_reference(ref)
    attempt = secrets.token_hex(12)
    def advance(row: Doc) -> None:
        if not valid(row) or row.get("technicianEmail") != email.casefold():
            raise HTTPException(404, "Assigned visit unavailable.")
        before = row["jobStatus"]
        if before == body.status:
            if before == "Resolved" and (body.otp is None or not hmac.compare_digest(otp(row),body.otp)
                    or cost(body.partsCost) != row["partsCost"] or cost(body.serviceCost) != row["serviceCost"]):
                raise HTTPException(409, "This visit was already closed with its saved invoice.")
            return
        if STEPS.index(body.status) != STEPS.index(before)+1:
            raise HTTPException(409, "Complete the next visit step in sequence.")
        if body.status == "Resolved":
            if not body.otp or body.partsCost is None or body.serviceCost is None:
                raise HTTPException(422, "Enter the customer completion code and both charges.")
            if row.get("_otpLockedUntil",0) > time.time():
                raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
            if row.get("_otpLockedUntil",0):
                row.update(_otpLockedUntil=0, _otpFailures=0)
            if not hmac.compare_digest(otp(row), body.otp):
                failures = row.get("_otpFailures",0)+1
                row.update(_otpFailures=failures, _otpAttempt=attempt)
                if failures >= 5:
                    row["_otpLockedUntil"] = time.time()+900
                return
            row.update(partsCost=cost(body.partsCost), serviceCost=cost(body.serviceCost), receiptStatus="pending")
        row.update(jobStatus=body.status,status=body.status,latestUpdate="Field visit · " + body.status,updatedAt=now())
    row = await desk.store.resource("bookings", ref, advance)
    if row.get("_otpAttempt") == attempt or row["jobStatus"] != body.status:
        raise HTTPException(422, "The customer completion code does not match.")
    if body.status == "Resolved":
        await finalize(desk, row)
        row = await doc_read(desk.store,"bookings",ref)
    else:
        await staff_updates.deliver(desk.store, await desk.store.get(row["sessionId"]), row["ticketId"], ref,
                                   "Technician", body.status, "Visit status changed to " + body.status + ".", "progress-" + body.status)
    return view(row, False)


async def note(desk: Desk, ref: str, email: str, message: staff_updates.StaffMessage) -> Doc:
    verify_reference(ref)
    row = await doc_read(desk.store, "bookings", ref)
    if not valid(row) or row.get("technicianEmail") != email.casefold():
        raise HTTPException(404, "Assigned visit unavailable.")
    if row.get("jobStatus") == "Resolved":
        raise HTTPException(409, "This service visit is already closed.")
    event_id = message.requestId or sha256(message.text.encode()).hexdigest()
    return await staff_updates.deliver(desk.store, await desk.store.get(row["sessionId"]), row["ticketId"], ref,
                                       "Technician", row["jobStatus"], message.text, "note-" + event_id)



async def close_zendesk(ticket: Doc, email: str) -> Doc:
    if not enabled() or not ticket.get("zendeskTicketId"):
        return {"provider": "FIRESTORE NATIVE"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            provider = Zendesk(client)
            status = await provider.lookup(ticket, email)
            if status["zendeskStatus"] not in {"solved","closed"}:
                await provider._update(ticket, {"status":"solved","comment":{"public":False,
                        "body":"Customer verified field visit · "+ticket["zendeskExternalId"]}}, ["vylkor-desk","vylkor-field-completed"], email)
                status = await provider.lookup(ticket, email)
            if status["zendeskStatus"] not in {"solved","closed"}:
                raise ToolError("Zendesk did not confirm closure.")
            return status
    except ZendeskAccessUnavailable:
        return {"provider":"FIRESTORE NATIVE","reason":"zendesk unavailable"}


async def ledger(row: Doc, context: Doc) -> Doc:
    proof = action_proofs(context).get("append_ledger", {})
    sheet = required_id("GOOGLE_SHEET_ID")
    match = re.fullmatch(r"([^!]+)!A([1-9]\d*):[A-Z]+([1-9]\d*)", str(proof.get("updatedRange", "")))
    if not match or match[2] != match[3] or proof.get("spreadsheetId") != sheet:
        raise ToolError("The original service ledger receipt requires review.")
    tab, n = match[1], match[2]
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet}/values/"
    async with httpx.AsyncClient(timeout=12) as client:
        gateway = Gateway(client)
        original = await gateway.workspace("GET", base + path_id(f"{tab}!A{n}"))
        if original.get("values") != [[row["reference"]]]:
            raise ToolError("The service ledger row no longer belongs to this visit.")
        # Public ledger contains an opaque visit reference and completion status only.
        target = base + path_id(f"{tab}!D{n}")
        await gateway.workspace("PUT", target, body={"values":[["RESOLVED"]]}, params={"valueInputOption":"RAW"})
        verified = await gateway.workspace("GET", target)
        if verified.get("values") != [["RESOLVED"]]:
            raise ToolError("The ledger has not confirmed the completed visit.")
        return {"updatedRange": f"{tab}!D{n}", "url": proof.get("url","")}


def links(context: Doc, ticket: Doc) -> list[tuple[str,str]]:
    evidence = action_proofs(context)
    doc = evidence.get("create_service_document", {}).get("url","")
    sheet = evidence.get("append_ledger",{}).get("url","")
    items = workspace_links(doc, sheet)
    public_visit = evidence.get("publish_visit_reference",{}).get("url")
    if public_visit:
        items.append(("Visit calendar",public_visit))
    if (zid := str(ticket.get("zendeskTicketId",""))).isdigit() and re.fullmatch(r"[a-z0-9-]+", str(ticket.get("zendeskTenant",""))):
        items.append(("Support ticket", f"https://{ticket['zendeskTenant']}.zendesk.com/hc/requests/{zid}"))
    return items


async def finalize(desk: Desk, row: Doc) -> None:
    context = await desk.store.get(row["sessionId"])
    if context.get("customerUid") != row["customerUid"]:
        raise HTTPException(409, "Visit ownership differs from the service call.")
    email = staff_updates.require_customer(context)
    def close(ticket: Doc) -> None:
        if ticket.get("customerUid") != row["customerUid"] or ticket.get("sessionId") != row["sessionId"]:
            raise HTTPException(409, "Visit ownership differs from the service ticket.")
        ticket.update(state="resolved", status="resolved", latestUpdate="Field visit completed and customer code verified.", updatedAt=now())
    ticket = await desk.store.resource("tickets", row["ticketId"], close)
    ref = row["reference"]
    async def slides() -> Doc:
        async with httpx.AsyncClient(timeout=18) as client:
            return await LiveTools(client,row["sessionId"],context).generate_slides({"metrics":await desk.metrics("live", fresh=True)})
    async def invoice() -> Doc:
        total = Decimal(row["partsCost"]) + Decimal(row["serviceCost"])
        fields = [("Visit", ref), ("Ticket", row["ticketId"]), ("Appliance", row.get("appliance","")), ("Visit time",row["slot"]),
                  ("Parts", "₹"+row["partsCost"]), ("Service", "₹"+row["serviceCost"]), ("Total", f"₹{total:.2f}")]
        if ticket.get("zendeskTicketId"):
            fields.append(("Zendesk ticket", "ZD-" + str(ticket["zendeskTicketId"])))
        return await field_mail.send(email,"Final service receipt · "+ref,"invoice-"+ref,
                  "Your technician completed the visit and verified your service completion code.",fields,links(context,ticket),binding=ticket,invoice=True)
    results = await asyncio.gather(
        effect(desk.store,"bookings",ref,"zendesk_close",lambda: close_zendesk(ticket,email),replayable=True),
        effect(desk.store,"bookings",ref,"ledger_close",lambda: ledger(row,context),replayable=True),
        effect(desk.store,"bookings",ref,"slides_close",slides,replayable=True),
        return_exceptions=True)
    # Deliver the invoice even when one of the independent Workspace updates is delayed.
    pending = any(isinstance(result,BaseException) for result in results)
    try:
        accepted = await effect(desk.store,"bookings",ref,"invoice",invoice)
        await staff_updates.deliver(desk.store, context, row["ticketId"], ref, "Technician", "Resolved",
                                   "Your technician completed the visit and verified your service completion code.",
                                   "progress-Resolved", receipt=accepted)
        if accepted.get("receiptHtmlSha256") and accepted.get("zendeskTicketId") and (queue := os.getenv("VYLKOR_FCR_TASK_QUEUE")):
            from .fcr_receipts import enqueue
            async def queue_receipt() -> Doc:
                await enqueue(row["sessionId"],queue,field_receipt=True)
                return {"queued":True}
            await effect(desk.store,"bookings",ref,"support_copy_task",queue_receipt,replayable=True)
    except HTTPException:
        pending = True
    state = "pending" if pending else "sent"
    await desk.store.resource("bookings",ref,lambda data:data.update(receiptStatus=state,updatedAt=now()))


async def handoff_confirmation(desk: Desk, context: Doc) -> None:
    """One distinct customer receipt after the operator resolves a real human handoff."""
    case = context.get("escalation") or {}
    if context["status"] != "resolved" or not case or case.get("status") != "resolved":
        return
    from .call_outcomes import upsert_service_ticket
    ticket = await upsert_service_ticket(desk.store,context,case)
    profile = context["customerProfile"]
    sid = context["id"]
    def claim(row: Doc) -> None:
        if not row:
            row.update(customerUid=context["customerUid"],sessionId=sid,reference=case["reference"])
        if row.get("customerUid") != context["customerUid"] or row.get("reference") != case["reference"]:
            raise HTTPException(409, "Handoff receipt ownership differs.")
    await desk.store.resource("vylkor_resolutions",sid,claim)
    async def final_mail() -> Doc:
        items = links(context,ticket)
        for action in case.get("dispatches",[]):
            if action.get("success") and action.get("proofUrl") and action["name"] in {"document","ledger","calendar"}:
                named = {"document":"Service summary", "ledger":"Case ledger", "calendar":"Callback calendar"}[action["name"]]
                if (named, action["proofUrl"]) not in items:
                    items.append((named,action["proofUrl"]))
        fields = [("Case",case["reference"]),("Ticket",ticket["ticketId"]),("Team",case["route"]),("Status","Resolved")]
        if ticket.get("zendeskTicketId"):
            fields.append(("Zendesk ticket", "ZD-"+str(ticket["zendeskTicketId"])))
        return await field_mail.send(profile["email"], "Your Vylkor Desk handoff is resolved · "+case["reference"],
          "handoff-final-"+sid, "Your service team has completed your handoff. Your case and service records are included below.",
          fields,items,binding=ticket)
    receipt = await effect(desk.store,"vylkor_resolutions",sid,"final_confirmation",final_mail)
    await staff_updates.case_update(desk.store, context, "Resolved",
                                    "Your service team has completed your handoff. Your case and service records are included below.",
                                    "resolved", receipt=receipt)
    await desk.store.update(sid,lambda d:d.update(finalConfirmation={"status":"accepted","messageId":receipt["messageId"],
                      "reference":ticket["ticketId"],"workflow":"human-resolution"}))


async def reconcile_invoice(store: Store, sid: str) -> str:
    from vylkor_mcp.common import public_ref
    row = await doc_read(store,"bookings",public_ref(sid))
    if not valid(row) or row.get("sessionId") != sid or row.get("jobStatus") != "Resolved":
        return "ineligible"
    if (row.get("supportCopyState") in {"solved","firestore_native"} or
            (row.get("supportCopyState") == "protected_external_edit" and row.get("supportCopyVersion") == 2)):
        return str(row["supportCopyState"])
    ticket = await doc_read(store,"tickets",row["ticketId"])
    if ticket.get("customerUid") != row["customerUid"] or ticket.get("sessionId") != sid:
        return "protected_external_edit"
    proof = row.get("_effects",{}).get("invoice",{}).get("receipt",{})
    if not proof.get("receiptHtmlSha256"):
        return "waiting_for_support_copy"
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            receipt = await Zendesk(client).reconcile_customer_receipt(ticket,row["email"],ticket["zendeskExternalId"],proof,field_visit=True)
    except ZendeskAccessUnavailable:
        receipt = {"state":"firestore_native"}
    state = str(receipt["state"])
    await store.resource("bookings",row["reference"],lambda d:d.update(supportCopyState=state,supportCopyVersion=2))
    return state
