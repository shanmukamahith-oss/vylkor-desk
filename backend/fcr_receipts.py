"""Reconcile the support copy of a confirmed repair using one named Cloud Task."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import os
import re
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from google.auth.exceptions import GoogleAuthError
import httpx

from vylkor_mcp.zendesk import Zendesk, ZendeskAccessUnavailable
from .call_outcomes import verified_profile
from .cloud_auth import adc_token
from .customer_auth import opened, signed
from .storage import Doc, Store, now

PATH = "/internal/fcr-receipts"
PURPOSE = "fcr-support-copy"
DONE = {"solved", "protected_external_edit", "review_required", "firestore_native"}


def eligible(doc: Doc) -> bool:
    case = doc.get("_closingCase") or {}
    return (doc.get("_fixed") is True and case.get("reason") == "SERVICE_COMPLETE"
            and doc.get("mode") == "live" and case.get("sessionId") == doc.get("id") and verified_profile(doc))


async def enqueue(sid: str, queue: str, *, field_receipt: bool = False, phone_phase: str = "", staff_email: bool = False, visit_work: bool = False, urgent_route: bool = False) -> None:
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    location = os.environ["GOOGLE_CLOUD_LOCATION"]
    origin = urlsplit(os.environ["PUBLIC_BASE_URL"])
    if (not re.fullmatch(r"[a-z][a-z0-9-]+", project) or not re.fullmatch(r"[a-z][a-z0-9-]+", location)
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", queue) or not re.fullmatch(r"[0-9a-f]{32}", sid)
            or origin.scheme != "https" or not origin.hostname or origin.username or origin.password
            or origin.path not in {"", "/"} or origin.query or origin.fragment):
        raise ValueError("Invalid receipt task configuration.")
    parent = f"projects/{project}/locations/{location}/queues/{queue}"
    tag, purpose, path = ("field","field-receipt-copy","/internal/field-receipts") if field_receipt else ("fcr",PURPOSE,PATH)
    if phone_phase:
        if field_receipt or phone_phase not in {"route", "close"}:
            raise ValueError("Invalid telephone task phase.")
        tag = purpose = "phone-handoff-" + phone_phase
        path = "/internal/phone-handoff/" + phone_phase
    if staff_email:
        if field_receipt or phone_phase:
            raise ValueError("A staff update must use its own delivery task.")
        tag = purpose = "staff-email"
        path = "/internal/staff-email"
    if visit_work:
        if field_receipt or phone_phase or staff_email:
            raise ValueError("Visit paperwork requires a dedicated receipt task.")
        tag = purpose = "visit-paperwork"
        path = "/internal/visit-paperwork"
    if urgent_route:
        if field_receipt or phone_phase or staff_email or visit_work:
            raise ValueError("Urgent email routing requires a dedicated receipt task.")
        tag = purpose = "urgent-email-route"
        path = "/internal/urgent-email-route"
    name = f"{parent}/tasks/{tag}-{sid}"
    ticket = signed(purpose, sid, 2 * 86400)
    task = {"name": name, "scheduleTime": (datetime.now(UTC) + timedelta(seconds=15)).isoformat(),
            "httpRequest": {"httpMethod": "POST", "url": f"https://{origin.netloc}{path}",
                            "headers": {"Authorization": "Bearer " + ticket}}}
    token = await asyncio.to_thread(adc_token)
    async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
        res = await client.post(f"https://cloudtasks.googleapis.com/v2/{parent}/tasks",
                                headers={"Authorization": f"Bearer {token}"}, json={"task": task})
    if res.status_code == 409 and res.json().get("error", {}).get("status") == "ALREADY_EXISTS":
        return
    res.raise_for_status()
    if res.json().get("name") != name:
        raise ValueError("Cloud Tasks did not confirm the named receipt task.")


async def ensure_queued(store: Store, doc: Doc) -> None:
    queue = os.getenv("VYLKOR_FCR_TASK_QUEUE")
    prior = (doc.get("_fcrReceipt") or {}).get("state")
    if not queue or not eligible(doc) or prior and prior != "enqueue_pending":
        return
    try:
        await enqueue(doc["id"], queue)
        state = "queued"
    except (httpx.HTTPError, GoogleAuthError, ValueError, KeyError):
        # The end of the call and a later lookup can retry the same task name.
        # A transient queue outage must not suppress a real customer confirmation.
        state = "enqueue_pending"

    def record(current: Doc) -> None:
        previous = (current.get("_fcrReceipt") or {}).get("state")
        if previous in {None, "enqueue_pending"}:
            current["_fcrReceipt"] = {"state": state, "updatedAt": now()}

    await store.update(doc["id"], record)


async def reconcile(store: Store, sid: str) -> str:
    doc = await store.get(sid)
    prior = (doc.get("_fcrReceipt") or {}).get("state")
    if prior in DONE:
        return str(prior)
    if not eligible(doc):
        return "ineligible"
    case = doc["_closingCase"]
    accepted = {r["name"]: r["data"] for r in case["dispatches"]
                if r.get("success") and r.get("reason") == case["reason"]}
    binding = accepted.get("zendesk", {})
    receipt = accepted.get("customer_email", {})
    confirmation = doc.get("finalConfirmation") or {}
    state = "firestore_native" if binding.get("ticketingMode") == "FIRESTORE NATIVE" else "waiting_for_support_copy"
    if (binding.get("routingVerified") and receipt.get("delivery") == "accepted-by-gmail"
            and receipt.get("messageId") and receipt["messageId"] == confirmation.get("messageId")
            and confirmation.get("status") == "accepted" and confirmation.get("reference") == case["reference"]):
        proof = dict(receipt)
        if digest := doc.get("_fcrLegacyEmailSha256"):
            proof["rfcMessageIdSha256"] = digest
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            try:
                provider = Zendesk(client)
                outcome = await provider.reconcile_first_contact(
                    binding, doc["customerProfile"]["email"], case["reference"], proof)
                if doc.get("sourceChannel") == "google-cx" and outcome.get("state") == "solved":
                    # Email ingestion may reopen the ticket between the first GET and
                    # the audit read. Only a post-audit observation can finish a phone job.
                    ticket = await provider._ticket(str(binding["zendeskTicketId"]), case["reference"])
                    await provider._verify_requester(ticket, doc["customerProfile"]["email"])
                    if ticket.get("status") != "solved":
                        outcome = {"state": "waiting_for_support_copy"}
            except ZendeskAccessUnavailable:
                outcome = {"state": "firestore_native"}
        state = str(outcome["state"])
        if state not in {"solved", "protected_external_edit", "waiting_for_support_copy", "firestore_native"}:
            raise ValueError("Unrecognized receipt reconciliation outcome.")
    if state == "waiting_for_support_copy" and datetime.now(UTC) - datetime.fromisoformat(case["createdAt"]) > timedelta(days=1):
        state = "review_required"

    def record(current: Doc) -> None:
        if (current.get("_fcrReceipt") or {}).get("state") not in DONE:
            current["_fcrReceipt"] = {"state": state, "updatedAt": now()}

    await store.update(sid, record)
    return state


def receipt_router(store: Store) -> APIRouter:
    router = APIRouter()

    @router.post(PATH, include_in_schema=False)
    async def receive(request: Request) -> Response:
        auth = request.headers.get("Authorization", "")
        sid = opened(PURPOSE, auth[7:]) if auth.startswith("Bearer ") else ""
        if (not os.getenv("VYLKOR_FCR_TASK_QUEUE") or not re.fullmatch(r"[a-f0-9]{32}", sid)):
            raise HTTPException(403, "Receipt task authentication required.")
        try:
            state = await reconcile(store, sid)
        except KeyError:
            raise HTTPException(503, "Receipt record not ready.") from None
        if state == "waiting_for_support_copy":
            raise HTTPException(503, "Waiting for the support copy.")
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @router.post("/internal/urgent-email-route", include_in_schema=False)
    async def urgent_email_route(request: Request) -> Response:
        from .urgent_receipts import reconcile as reconcile_urgent
        auth = request.headers.get("Authorization", "")
        key = opened("urgent-email-route", auth[7:]) if auth.startswith("Bearer ") else ""
        if not os.getenv("VYLKOR_FCR_TASK_QUEUE") or not re.fullmatch(r"[a-f0-9]{32}", key):
            raise HTTPException(403, "Priority receipt authentication required.")
        if await reconcile_urgent(store, key) == "waiting_for_support_copy":
            raise HTTPException(503, "Waiting for the priority support copy.")
        return Response(status_code=204)

    return router
