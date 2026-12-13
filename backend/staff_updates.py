"""Customer-bound written staff updates with an idempotent Gmail delivery receipt."""
from __future__ import annotations

import logging
import os
from hashlib import sha256
from typing import Literal

from fastapi import HTTPException
from pydantic import ConfigDict, Field, field_validator

from . import field_mail
from .call_outcomes import service_ticket_id, upsert_service_ticket, verified_profile
from .customer_auth import Input
from .fcr_receipts import enqueue
from .field_data import doc_read, effect, rows
from .storage import Doc, Store, now

COLLECTION = "vylkor_staff_updates"
StaffTeam = Literal["Supervisor", "Technician"]


class StaffMessage(Input):
    model_config = ConfigDict(str_strip_whitespace=False)
    text: str = Field(min_length=1, max_length=2000)
    requestId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,96}$")

    @field_validator("text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Enter a message to the customer.")
        return value


def require_customer(context: Doc) -> str:
    if not verified_profile(context):
        raise HTTPException(409, "This caller has no verified email address. Pair their service profile first.")
    return str(context["customerProfile"]["email"])


def public(row: Doc) -> Doc:
    return {**{k: row[k] for k in ("ticketId", "reference", "team", "status", "message", "createdAt")},
            "emailStatus": "accepted" if row.get("_effects", {}).get("email", {}).get("state") == "done" else "pending"}


async def history(store: Store, uid: str, ticket_id: str = "") -> list[Doc]:
    result = (await rows(store, COLLECTION, "ticketId", ticket_id, limit=None) if ticket_id
              else await rows(store, COLLECTION, "customerUid", uid, limit=None))
    return sorted((public(row) for row in result if row.get("customerUid") == uid),
                  key=lambda row: row["createdAt"], reverse=True)


async def deliver(store: Store, context: Doc, ticket_id: str, reference: str, team: StaffTeam,
                  status: str, message: str, event_id: str, *, receipt: Doc | None = None) -> Doc:
    require_customer(context)
    ticket = await doc_read(store, "tickets", ticket_id)
    if (ticket.get("ticketId") != ticket_id or ticket.get("sessionId") != context["id"]
            or ticket.get("customerUid") != context["customerUid"]):
        raise HTTPException(409, "Customer and ticket ownership could not be verified.")
    uid = context["customerUid"]
    doc_id = sha256(f"{uid}|{ticket_id}|{reference}|{event_id}".encode()).hexdigest()[:32]
    data = {"customerUid": uid, "sessionId": context["id"], "ticketId": ticket_id, "reference": reference,
            "team": team, "status": status, "message": message}
    def record(row: Doc) -> None:
        if not row:
            row.update(data, createdAt=now())
        elif any(row.get(k) != v for k, v in data.items() if k != "status"):
            # The original status stays with a note when a visit advances before its reply is acknowledged.
            raise HTTPException(409, "This update ID was already used for a different message.")
    saved = await store.resource(COLLECTION, doc_id, record)

    if receipt is None and not saved.get("_effects", {}).get("email") and (queue := os.getenv("VYLKOR_FCR_TASK_QUEUE")):
        # A named signed Cloud Task can finish an interrupted/definitively rejected send.
        # An ambiguous Gmail acknowledgement is kept for review instead of resubmission.
        try:
            await enqueue(doc_id, queue, staff_email=True)
        except Exception:
            logging.getLogger(__name__).warning("Staff email recovery task unavailable; attempting delivery directly.")
    if receipt is None:
        return await send_pending(store, doc_id)
    if not receipt.get("messageId"):
        raise HTTPException(503, "The original receipt is awaiting Gmail acknowledgement.")
    async def original() -> Doc:
        return receipt
    await effect(store, COLLECTION, doc_id, "email", original)
    return {**public(saved), "emailStatus": "accepted"}


async def send_pending(store: Store, doc_id: str) -> Doc:
    row = await doc_read(store, COLLECTION, doc_id)
    if not row:
        raise HTTPException(404, "Staff update unavailable.")
    if row.get("_effects", {}).get("email", {}).get("state") == "done":
        return public(row)
    context = await store.get(row["sessionId"])
    email = require_customer(context)
    ticket = await doc_read(store, "tickets", row["ticketId"])
    if (ticket.get("ticketId") != row["ticketId"] or ticket.get("sessionId") != row["sessionId"]
            or row["customerUid"] != context["customerUid"] or ticket.get("customerUid") != row["customerUid"]):
        raise HTTPException(409, "Customer and ticket ownership could not be verified.")
    async def send() -> Doc:
        fields = [("Ticket", row["ticketId"]), ("Reference", row["reference"]), ("Team", row["team"]),
                  ("Status", row["status"]), ("Updated at (UTC)", row["createdAt"]), ("Message", row["message"])]
        result = await field_mail.send(email, f"{row['team']} update · {row['ticketId']}", "staff-" + doc_id,
                                       "Your service team has an update for you.", fields, [], binding=ticket, optional_thread=True)
        if not result.get("messageId"):
            raise ValueError("Gmail acknowledgement missing.")
        return result
    receipt = await effect(store, COLLECTION, doc_id, "email", send)
    if ticket.get("priority") == "urgent":
        from .urgent_receipts import queue_receipt
        case: Doc = next((c for c in (context.get("escalation"), context.get("_specialistCase")) if c and c["reference"] == row["reference"]), {})
        await queue_receipt(store, context, case, receipt)
    return {**public(row), "emailStatus": "accepted"}


async def case_update(store: Store, context: Doc, status: str, message: str, event_id: str,
                      *, receipt: Doc | None = None) -> Doc:
    require_customer(context)
    case = context["escalation"]
    ticket_id = service_ticket_id(context["id"], case)
    if not await doc_read(store, "tickets", ticket_id):
        await upsert_service_ticket(store, context, case)
    team: StaffTeam = "Technician" if case["reason"] == "TECHNICAL_SPECIALIST" else "Supervisor"
    return await deliver(store, context, ticket_id, case["reference"], team, status, message, event_id, receipt=receipt)
