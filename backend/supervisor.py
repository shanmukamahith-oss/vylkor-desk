"""Capability-scoped supervisor views and resumable Firestore streams."""
import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import suppress

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .customer_auth import identity_from_connection, is_supervisor
from .service import Desk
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


def inbox_item(row: Doc) -> Doc:
    return {**row, "ref": row["reference"], "status": "taken" if row["status"] == "accepted" else row["status"],
            "summary": row.get("summary") or row["route"],
            "risks": row.get("risks", [])}


class Reply(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def supervisor_router(desk: Desk) -> APIRouter:
    router = APIRouter(prefix="/api/supervisor")

    async def require_supervisor(request: Request) -> None:
        if not is_supervisor(await identity_from_connection(request,desk.store)):
            raise HTTPException(403,"Supervisor role required.")

    def own_rows(session: Doc) -> list[Doc]:
        record = session.get("escalation")
        return [inbox_item({**record, "risks": session["risks"], "summary": session["summary"]})] if record else []

    @router.get("/inbox")
    async def inbox(request: Request) -> Doc:
        await require_supervisor(request)
        return {"items": [inbox_item(row) for row in await desk.inbox() if visible_case(row)]}

    @router.get("/inbox/events")
    async def events(request: Request) -> StreamingResponse:
        await require_supervisor(request)
        async def changes() -> AsyncIterator[Doc]:
            async for rows in desk.watch_inbox():
                yield {"items": [inbox_item(row) for row in rows if visible_case(row)]}
        return event_stream(changes(),request)

    async def lookup(ref: str, request: Request) -> Doc:
        await require_supervisor(request)
        try:
            row = await desk.escalation_by_reference(ref)
            if not visible_case(row):
                raise KeyError(ref)
            return await desk.get(row["sessionId"])
        except KeyError:
            raise HTTPException(404,"Escalation unavailable.") from None

    def detail(session: Doc) -> Doc:
        return {"item": own_rows(session)[0], "session": session}

    @router.get("/escalations/{ref}")
    async def inspect(ref: str, request: Request) -> Doc:
        return detail(await lookup(ref, request))

    @router.post("/escalations/{ref}/takeover")
    async def accept(ref: str, request: Request) -> Doc:
        session = await lookup(ref, request)
        return detail(await desk.takeover(session["id"]))

    @router.post("/escalations/{ref}/message")
    async def reply(ref: str, body: Reply, request: Request) -> Doc:
        session = await lookup(ref, request)
        return detail(await desk.supervisor_text(session["id"], body.text))

    @router.post("/escalations/{ref}/resolve")
    async def resolve(ref: str, request: Request) -> Doc:
        session = await lookup(ref, request)
        return detail(await desk.resolve(session["id"]))
    return router
