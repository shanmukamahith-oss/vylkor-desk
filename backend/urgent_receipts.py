"""Repair a Zendesk assignment changed by Vylkor's own inbound support copy."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import os
import re

import httpx
from fastapi import HTTPException

from vylkor_mcp.zendesk import Zendesk, ZendeskAccessUnavailable
from .call_outcomes import verified_profile
from .field_data import doc_read
from .storage import Doc, Store, now
from google.auth.exceptions import GoogleAuthError

COLLECTION = "vylkor_urgent_email_routes"
TERMINAL = {"assigned", "protected_external_edit", "review_required", "firestore_native"}


async def queue_receipt(store: Store, context: Doc, case: Doc, receipt: Doc) -> None:
    from .fcr_receipts import enqueue
    queue = os.getenv("VYLKOR_FCR_TASK_QUEUE")
    if not queue or not verified_profile(context) or not receipt.get("messageId") or not receipt.get("receiptHtmlSha256"):
        return
    binding: Doc = next((r["data"] for r in case.get("dispatches", []) if r["name"] == "zendesk" and r.get("success")
                    and r.get("reason") == case.get("reason") and r["data"].get("routingVerified")), {})
    if (not binding or not binding.get("groupId") or not binding.get("zendeskTicketId")
            or str(binding["zendeskTicketId"]) != str(receipt.get("zendeskTicketId")) or case.get("priority") != "urgent"):
        return
    ref = case["reference"]
    key = sha256((ref + "|" + receipt["messageId"]).encode()).hexdigest()[:32]
    def initialize(job: Doc) -> None:
        if not job:
            job.update(sessionId=context["id"], customerUid=context["customerUid"], reference=ref,
                       binding=binding, reason=case["reason"], receipt=receipt,
                       createdAt=now(), state="enqueue_pending")
    job = await store.resource(COLLECTION, key, initialize)
    if job["state"] == "enqueue_pending":
        try:
            await enqueue(key, queue, urgent_route=True)
        except (httpx.HTTPError, GoogleAuthError, ValueError):
            # Preserve the accepted Gmail receipt. The next session read recovers the same named job.
            def pending(doc: Doc) -> None:
                pending_jobs = doc.setdefault("_urgentQueuePending", [])
                if key not in pending_jobs:
                    pending_jobs.append(key)
            await store.update(context["id"], pending)
            return
        await store.resource(COLLECTION, key, lambda row: row.update(state="queued") if row["state"] == "enqueue_pending" else None)


async def reconcile(store: Store, key: str) -> str:
    job = await doc_read(store, COLLECTION, key)
    if not job:
        raise HTTPException(503, "Waiting for the priority email receipt.")
    if job["state"] in TERMINAL:
        return str(job["state"])
    session = await store.get(job["sessionId"])
    case: Doc = next((c for c in (session.get("escalation"), session.get("_specialistCase"))
                 if c and c.get("reference") == job["reference"] and c.get("reason") == job["reason"]), {})
    if not case or not verified_profile(session) or session["customerUid"] != job["customerUid"]:
        outcome = {"state":"protected_external_edit"}
    else:
        async with httpx.AsyncClient(timeout=12) as client:
            try:
                outcome = await Zendesk(client).reconcile_urgent_group(job["binding"], case, session["customerProfile"]["email"], job["receipt"])
            except ZendeskAccessUnavailable:
                outcome = {"state":"firestore_native"}
    if outcome["state"] == "waiting_for_support_copy" and datetime.now(UTC) - datetime.fromisoformat(job["createdAt"]) > timedelta(days=1):
        outcome = {"state":"review_required"}
    await store.resource(COLLECTION, key, lambda row: row.update(**outcome, updatedAt=now()) if row["state"] not in TERMINAL else None)
    return str(outcome["state"])


async def recover_queued(store: Store, session: Doc) -> None:
    from .fcr_receipts import enqueue
    queue = os.getenv("VYLKOR_FCR_TASK_QUEUE")
    for key in session.get("_urgentQueuePending", []) if queue else []:
        try:
            await enqueue(key, str(queue), urgent_route=True)
        except (httpx.HTTPError, GoogleAuthError, ValueError):
            return
        await store.resource(COLLECTION, key, lambda job: job.update(state="queued") if job.get("state") == "enqueue_pending" else None)
        def clear(doc: Doc) -> None:
            if key in doc.get("_urgentQueuePending", []):
                doc["_urgentQueuePending"].remove(key)
        await store.update(session["id"], clear)
