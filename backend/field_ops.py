"""Field service, scheduled callback and staff administration HTTP endpoints."""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import datetime
from hashlib import sha256
import json
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator
from . import callbacks, field_jobs, staff_updates
from .customer_auth import Input, identity_from_connection, opened
from .field_data import CALLBACKS, CONFIG, STAFF, doc_read, email_key, owner_email, role_for, rows, settings, watch
from .service import Desk
from .storage import Doc, Store, now
from .supervisor import event_stream

CLOCK = r"^(?:[01]\d|2[0-3]):[0-5]\d$"


class Preferences(Input):
    refundThreshold: int = Field(ge=0, le=10000000)
    workingStart: str = Field(pattern=CLOCK)
    workingEnd: str = Field(pattern=CLOCK)

    @model_validator(mode="after")
    def sequence(self) -> Preferences:
        if self.workingEnd <= self.workingStart:
            raise ValueError("Working hours must end after opening.")
        return self


class Email(Input):
    email: str = Field(pattern=r"^[^\s@<>/]+@[^\s@<>/]+\.[^\s@<>/]+$", max_length=254)


class Role(Email):
    role: Literal["customer", "technician","supervisor","admin"]


async def role(request: Request, desk: Desk, *roles: str) -> Doc:
    user = await identity_from_connection(request, desk.store)
    if roles and user.get("role") not in roles:
        raise HTTPException(403, "Your staff role does not have access.")
    return user


def test_date(slot: str) -> bool:
    try:
        return datetime.fromisoformat(slot).date().isoformat() == "2099-12-06"
    except (ValueError, TypeError):
        return bool(re.fullmatch(r"(?:0?6\s+Dec(?:ember)?[,]?\s+2099)(?:\s+(?:at\s+)?[\d:. ]+(?:AM|PM|IST)?)*", str(slot).strip(),re.I))


def qa_address(address: object) -> bool:
    sentinels = {"qa-01 test address", "qa-01 test address – no field visit", "qa-01 test address - no field visit"}
    if isinstance(address, dict):
        return any(str(address.get(part,"")).strip().casefold() in sentinels for part in ("line1","street","landmark"))
    return isinstance(address,str) and address.strip().casefold() in sentinels


async def qa_records(store: Store, uid: str) -> list[Doc]:
    owner = await doc_read(store, "users", uid)
    if not owner_email() or owner.get("email","").casefold() != owner_email() or owner.get("uid") != uid:
        return []
    result = []
    if qa_address(owner.get("address")):
        result.append({"kind":"profile","reference":uid})
    visits = [r for r in await rows(store, "bookings", "customerUid", uid) if not r.get("_qaArchived") and test_date(r.get("slot",""))]
    for visit in visits:
        result.append({"kind":"booking","reference":visit["reference"]})
        ticket = await doc_read(store,"tickets",visit["ticketId"])
        if (ticket.get("customerUid") == uid and ticket.get("sessionId") == visit.get("sessionId")
                and ticket.get("ticketId") == visit.get("ticketId") and not ticket.get("_qaArchived")
                and (test_date(ticket.get("slot","")) or ticket.get("reference") == visit["reference"])):
            result.append({"kind":"ticket","reference":ticket["ticketId"],"booking":visit["reference"]})
    return result


async def cleanup(store: Store, uid: str) -> int:
    changed = 0
    candidates = await qa_records(store,uid)
    # Ticket first: its verified booking still exists if the cleanup is interrupted.
    for item in sorted(candidates,key=lambda x: x["kind"] != "ticket"):
        kind = item["kind"]
        key = item["reference"]
        original = await doc_read(store, "users", key) if kind == "profile" else {}
        marker = (original.get("address"),original.get("location"))
        if kind == "profile" and qa_address(marker[0]):
            digest = sha256(json.dumps(marker,sort_keys=True).encode()).hexdigest()[:20]
            await store.resource(CONFIG,"qa-owner-"+digest,lambda record:record.update(
                owner=uid, address=marker[0], location=marker[1], archivedAt=now()))
        def archive(row: Doc) -> None:
            if kind == "profile":
                if row.get("uid") == uid and row.get("email","").casefold() == owner_email() and qa_address(row.get("address")) and marker == (row.get("address"),row.get("location")):
                    row["address"] = {}
                    row.pop("location",None)
                    row["updatedAt"] = now()
            elif row.get("customerUid") == uid and not row.get("_qaArchived"):
                if test_date(row.get("slot","")) or (kind == "ticket" and row.get("reference") == item.get("booking")):
                    row["_qaArchived"] = now()
        after = await store.resource({"profile":"users","ticket":"tickets","booking":"bookings"}[kind], key, archive)
        changed += int(bool(after.get("_qaArchived") or (kind == "profile" and not qa_address(after.get("address")))))
    return changed


async def owner_uid(store: Store) -> str:
    if not owner_email():
        return ""
    matches = await rows(store,"users","email",owner_email(),limit=5)
    return str(matches[0].get("uid","")) if len(matches) == 1 else ""


def sorted_callbacks(records: list[Doc]) -> Doc:
    return {"items": [callbacks.public(r) for r in sorted(records, key=lambda r: r["slot"],reverse=True)]}


def ops_router(desk: Desk) -> APIRouter:
    router = APIRouter()
    store = desk.store

    @router.get("/api/callbacks")
    async def my_callbacks(request: Request) -> Doc:
        identity = await role(request,desk)
        return sorted_callbacks(await rows(store,CALLBACKS,"customerUid",identity["uid"]))

    @router.get("/api/callbacks/events")
    async def callback_events(request: Request) -> StreamingResponse:
        identity = await role(request,desk)
        async def items() -> AsyncIterator[Doc]:
            async with aclosing(watch(store,CALLBACKS,"customerUid",identity["uid"])) as stream:
                async for batch in stream:
                    yield sorted_callbacks(batch)
        return event_stream(items(),request)

    @router.post("/api/callbacks")
    async def create_callback(request: Request, body: callbacks.Appointment) -> Doc:
        identity = await role(request,desk)
        return await callbacks.schedule(store,identity["uid"],body)

    @router.post("/api/callbacks/{callback_id}/reschedule")
    async def move_callback(request: Request, callback_id: str, body: callbacks.Slot) -> Doc:
        identity = await role(request,desk)
        return await callbacks.reschedule(store,identity["uid"],callback_id,body.slot)

    @router.post("/api/callbacks/{callback_id}/answer")
    async def answer_callback(request: Request, callback_id: str) -> Doc:
        identity = await role(request,desk)
        return await callbacks.answer(desk,identity["uid"],callback_id)

    @router.post("/internal/scheduled-callbacks/{callback_id}/{generation}")
    async def deliver(request: Request, callback_id: str, generation: int) -> Doc:
        await callbacks.authorize_task(request,callback_id,generation)
        return await callbacks.ring(store,callback_id,generation)

    @router.post("/internal/scheduled-callbacks/{callback_id}/{generation}/confirmation", include_in_schema=False)
    async def callback_confirmation(request: Request, callback_id: str, generation: int) -> Doc:
        await callbacks.authorize_task(request, callback_id, generation, confirmation=True)
        return await callbacks.confirm_email(store, callback_id, generation)

    @router.post("/internal/visit-paperwork", include_in_schema=False)
    async def visit_paperwork(request: Request) -> Doc:
        sid = opened("visit-paperwork", request.headers.get("authorization", "").removeprefix("Bearer "))
        if not re.fullmatch(r"[0-9a-f]{32}", sid):
            raise HTTPException(403, "Visit task authorization required.")
        return await desk.finish_visit_paperwork(sid)

    @router.post("/internal/staff-email", include_in_schema=False)
    async def staff_email_task(request: Request) -> Doc:
        update_id = opened("staff-email", request.headers.get("authorization", "").removeprefix("Bearer "))
        if not re.fullmatch(r"[0-9a-f]{32}", update_id):
            raise HTTPException(403, "Staff email task authorization required.")
        result = await staff_updates.send_pending(store, update_id)
        return {"status": result["emailStatus"]}

    @router.post("/internal/field-receipts",include_in_schema=False)
    async def audit_field_receipt(request: Request) -> Doc:
        sid = opened("field-receipt-copy", request.headers.get("authorization","").removeprefix("Bearer "))
        if not re.fullmatch(r"[0-9a-f]{32}",sid):
            raise HTTPException(403,"Invoice task authorization required.")
        status = await field_jobs.reconcile_invoice(store,sid)
        if status == "waiting_for_support_copy":
            raise HTTPException(503,"Waiting for the linked support copy.")
        return {"status":status}

    @router.get("/api/admin/callbacks")
    async def callback_queue(request: Request) -> Doc:
        await role(request,desk,"admin","supervisor")
        return sorted_callbacks(await rows(store,CALLBACKS))

    @router.post("/api/admin/callbacks/{callback_id}/ring")
    async def test_ring(request: Request, callback_id: str) -> Doc:
        await role(request,desk,"admin","supervisor")
        return await callbacks.ring(store,callback_id,None)

    @router.get("/api/me/jobs")
    async def my_visits(request: Request) -> Doc:
        identity = await role(request,desk)
        return await field_jobs.views(store,await rows(store,"bookings","customerUid",identity["uid"]),True)

    @router.get("/api/me/jobs/events")
    async def visit_events(request: Request) -> StreamingResponse:
        identity = await role(request,desk)
        async def visits() -> AsyncIterator[Doc]:
            async with aclosing(watch(store,"bookings","customerUid",identity["uid"])) as stream:
                async for batch in stream:
                    yield await field_jobs.views(store,batch,True)
        return event_stream(visits(),request)

    @router.get("/api/technician/jobs")
    async def assigned(request: Request) -> Doc:
        tech = await role(request,desk,"technician","supervisor","admin")
        return await field_jobs.views(store,await rows(store,"bookings","technicianEmail",tech["email"].casefold()))

    @router.get("/api/admin/jobs")
    async def dispatch(request: Request) -> Doc:
        await role(request,desk,"admin","supervisor")
        return await field_jobs.views(store,await rows(store,"bookings"))

    @router.post("/api/admin/jobs/{ref}/assign")
    async def assign(request: Request, ref: str, body: Email) -> Doc:
        await role(request,desk,"admin","supervisor")
        return await field_jobs.assign(store,ref,body.email)

    @router.post("/api/technician/jobs/{ref}/status")
    async def progress(request: Request, ref: str, body: field_jobs.Progress) -> Doc:
        tech = await role(request,desk,"technician","supervisor","admin")
        return await field_jobs.progress(desk,ref,tech["email"],body)

    @router.post("/api/technician/jobs/{ref}/message")
    async def message(request: Request, ref: str, body: staff_updates.StaffMessage) -> Doc:
        tech = await role(request, desk, "technician", "supervisor", "admin")
        return await field_jobs.note(desk, ref, tech["email"], body)

    @router.post("/api/technician/jobs/{ref}/receipt")
    async def retry_invoice(request: Request, ref: str) -> Doc:
        tech = await role(request,desk,"technician","supervisor","admin")
        field_jobs.verify_reference(ref)
        row = await doc_read(store,"bookings",ref)
        if not field_jobs.valid(row) or row.get("technicianEmail") != tech["email"].casefold():
            raise HTTPException(404,"Assigned visit unavailable.")
        if row.get("jobStatus") != "Resolved":
            raise HTTPException(409,"Verify the customer completion code before issuing the invoice.")
        await field_jobs.finalize(desk,row)
        return field_jobs.view(await doc_read(store,"bookings",ref),False)

    @router.get("/api/admin/settings")
    async def config(request: Request) -> Doc:
        await role(request,desk,"admin","supervisor")
        staff = [{k:r[k] for k in ("email","role")} for r in await rows(store,STAFF) if r.get("role") != "customer"]
        if owner_email() and not any(r["email"] == owner_email() for r in staff):
            staff.append({"email":owner_email(),"role":"admin"})
        counts = await store.totals("customer")
        metrics = await desk.metrics("live")
        return {**await settings(store),"staff": staff, "metrics": {**metrics,"knownOutcomes":counts.get("knownOutcomes",0),
                       "fixed":counts.get("fixed",0),"meanLatencyMs":metrics.get("avgLatencyMs")}}

    @router.put("/api/admin/settings")
    async def configure(request: Request, body: Preferences) -> Doc:
        await role(request,desk,"admin")
        await store.resource(CONFIG,"settings",lambda record: record.update(body.model_dump()))
        return await config(request)

    @router.put("/api/admin/staff")
    async def staff_role(request: Request, body: Role) -> Doc:
        actor = await role(request,desk,"admin")
        email = body.email.casefold()
        if email == owner_email():
            raise HTTPException(409,"The configured project owner's admin role is permanent.")
        if body.role == "admin" and actor["email"].casefold() != owner_email():
            raise HTTPException(403,"Only the configured project owner can grant administrator access.")
        def grant(record: Doc) -> None:
            if record.get("role") == "admin" and actor["email"].casefold() != owner_email():
                raise HTTPException(403,"Only the configured project owner can change administrators.")
            record.update(email=email,role=body.role,updatedAt=now(),grantedBy=actor["uid"])
        await store.resource(STAFF,email_key(email),grant)
        return {"email":email,"role":body.role}

    @router.get("/api/admin/qa")
    async def qa(request: Request) -> Doc:
        await role(request,desk,"admin","supervisor")
        uid = await owner_uid(store)
        records = await qa_records(store,uid) if uid else []
        return {"items":[{"kind":r["kind"],"reference":"Owner profile" if r["kind"]=="profile" else r["reference"]} for r in records]}

    @router.post("/api/admin/qa/cleanup")
    async def clean(request: Request) -> Doc:
        await role(request,desk,"admin")
        uid = await owner_uid(store)
        return {"removed":await cleanup(store,uid) if uid else 0}
    return router
