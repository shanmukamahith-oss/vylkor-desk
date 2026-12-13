"""Capability-scoped supervisor views and resumable Firestore streams."""
import asyncio
import json
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, suppress

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from . import staff_updates
from .call_outcomes import service_ticket_id, verified_profile
from .customer_auth import identity_from_connection, is_supervisor
from .service import Desk, DeskError
from .storage import Doc


def event_stream(source: AsyncIterator[Doc], request: Request,
                 terminal: Callable[[Doc], bool] | None = None) -> StreamingResponse:
    async def stream() -> AsyncIterator[str]:
        deadline = time.monotonic() + 265
        task: asyncio.Future[Doc] | None = None
        try:
            while time.monotonic() < deadline and not await request.is_disconnected():
                if task is None:
                    task = asyncio.ensure_future(anext(source))
                done, _ = await asyncio.wait({task}, timeout=12)
                if not done:
                    yield ": keepalive\n\n"
                    continue
                try:
                    item = task.result()
                except StopAsyncIteration:
                    break
                task = None
                yield "data: " + json.dumps(item, separators=(",", ":")) + "\n\n"
                if terminal and terminal(item):
                    break
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if close := getattr(source, "aclose", None):
                with suppress(RuntimeError):
                    await close()
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


def visible_case(row: Doc) -> bool:
    return bool(row.get("customerUid") or row.get("sourceChannel") == "google-cx")


def can_handle(identity: Doc, case: Doc) -> bool:
    return is_supervisor(identity) or (identity.get("role") == "technician" and case.get("reason") == "TECHNICAL_SPECIALIST")


def inbox_item(row: Doc) -> Doc:
    return {**row, "ref": row["reference"], "status": "taken" if row["status"] == "accepted" else row["status"],
            "summary": row.get("summary") or row["route"],
            "risks": row.get("risks", [])}


def supervisor_router(desk: Desk) -> APIRouter:
    router = APIRouter(prefix="/api/supervisor")

    async def require_staff(request: Request, supervisor_only: bool = False) -> Doc:
        user = await identity_from_connection(request, desk.store)
        if not is_supervisor(user) and (supervisor_only or user.get("role") != "technician"):
            raise HTTPException(403,"Staff access required.")
        return user

    def own_rows(session: Doc) -> list[Doc]:
        record = session.get("escalation")
        return [inbox_item({**record, "risks": session["risks"], "summary": record.get("summary") or session["summary"]})] if record else []

    @router.get("/inbox")
    async def inbox(request: Request) -> Doc:
        user = await require_staff(request)
        return {"items": [inbox_item(row) for row in await desk.inbox(technical=not is_supervisor(user)) if visible_case(row) and can_handle(user,row)]}

    @router.get("/zendesk-tickets")
    async def booking_tickets(request: Request, after: str = Query("", pattern=r"^(?:VKT-[0-9A-F]{14})?$")) -> Doc:
        await require_staff(request, supervisor_only=True)
        tenant = os.getenv("ZENDESK_SUBDOMAIN", "").strip()
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", tenant):
            return {"tickets": [], "nextCursor": None}
        size = 25
        rows = await desk.store.linked_booking_tickets(tenant, after, size + 1)
        tickets = []
        for _, row in rows[:size]:
            number = str(row.get("zendeskTicketId", ""))
            if row.get("customerUid") and row.get("zendeskExternalId") and re.fullmatch(r"[1-9][0-9]{0,18}", number):
                tickets.append({"externalId": "ZD-" + number,
                                "proofUrl": f"https://{tenant}.zendesk.com/agent/tickets/{number}"})
        return {"tickets": tickets, "nextCursor": rows[size - 1][0] if len(rows) > size else None}

    @router.get("/inbox/events")
    async def events(request: Request) -> StreamingResponse:
        initial_user = await require_staff(request)
        async def changes() -> AsyncIterator[Doc]:
            async for rows in desk.watch_inbox(technical=not is_supervisor(initial_user)):
                try:
                    user = await identity_from_connection(request,desk.store,refresh=True)
                except HTTPException:
                    return
                if not is_supervisor(user) and user.get("role") != "technician":
                    return
                yield {"items": [inbox_item(row) for row in rows if visible_case(row) and can_handle(user,row)]}
        return event_stream(changes(),request)

    async def lookup(ref: str, request: Request) -> Doc:
        user = await require_staff(request)
        try:
            row = await desk.escalation_by_reference(ref)
            if not visible_case(row) or not can_handle(user,row):
                raise KeyError(ref)
            session = desk.case_context(await desk.get(row["sessionId"]), ref=ref)
            current = session.get("escalation") or {}
            if current.get("reference") != ref or not can_handle(user,current):
                raise KeyError(ref)
            return session
        except (KeyError, DeskError):
            raise HTTPException(404,"Escalation unavailable.") from None

    async def detail(session: Doc) -> Doc:
        case = session["escalation"]
        known = verified_profile(session)
        updates = (await staff_updates.history(desk.store, session["customerUid"], service_ticket_id(session["id"], case))
                   if known else [])
        return {"item": own_rows(session)[0], "session": session, "canEmail": known, "updates": updates}

    @router.get("/escalations/{ref}")
    async def inspect(ref: str, request: Request) -> Doc:
        return await detail(await lookup(ref, request))

    @router.get("/escalations/{ref}/events")
    async def case_events(ref: str, request: Request) -> StreamingResponse:
        first = await lookup(ref, request)
        async def updates() -> AsyncIterator[Doc]:
            async with aclosing(desk.listen(first["id"])) as stream:
                async for current in stream:
                    try:
                        current = desk.case_context(current, ref=ref)
                        case = current["escalation"]
                        staff = await identity_from_connection(request,desk.store,refresh=True)
                    except (HTTPException, DeskError):
                        break
                    if case.get("reference") != ref or not can_handle(staff,case):
                        break
                    yield await detail(current)
        return event_stream(updates(),request,lambda event: event["item"]["status"] == "resolved")

    @router.post("/escalations/{ref}/takeover")
    async def accept(ref: str, request: Request) -> Doc:
        session = await lookup(ref, request)
        staff_updates.require_customer(session)
        updated = await desk.takeover(session["id"], case_reason=session["escalation"]["reason"])
        await staff_updates.case_update(desk.store, updated, "Accepted", "Your service team accepted this case for email follow-up.", "accepted")
        return await detail(updated)

    @router.post("/escalations/{ref}/message")
    async def reply(ref: str, body: staff_updates.StaffMessage, request: Request) -> Doc:
        session = await lookup(ref, request)
        updated = await desk.supervisor_text(session["id"], body.text, request_id=body.requestId,
                                             case_reason=session["escalation"]["reason"])
        return await detail(updated)

    @router.post("/escalations/{ref}/resolve")
    async def resolve(ref: str, request: Request) -> Doc:
        session = await lookup(ref, request)
        staff_updates.require_customer(session)
        return await detail(await desk.resolve(session["id"],case_reason=session["escalation"]["reason"]))
    return router
