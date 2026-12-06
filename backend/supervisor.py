"""Capability-scoped supervisor views and resumable Firestore streams."""
import asyncio
import hmac
import json
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import suppress

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .service import Desk
from .storage import Doc


def operator(request: Request) -> bool:
    expected = os.getenv("VYLKOR_OPERATOR_SECRET") or os.getenv("VYLKOR_LIVE_ACCESS_KEY", "")
    return bool(expected and hmac.compare_digest(expected.encode(), request.headers.get("X-Live-Key", "").encode()))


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


def inbox_item(row: Doc) -> Doc:
    return {**row, "ref": row["reference"], "status": "taken" if row["status"] == "accepted" else row["status"],
            "summary": row.get("summary") or row["route"],
            "risks": row.get("risks", [])}


class Reply(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def supervisor_router(desk: Desk) -> APIRouter:
    router = APIRouter(prefix="/api/supervisor")

    async def scope(request: Request) -> str | None:
        if operator(request):
            return None
        sid = request.headers.get("X-Session-Id", "")
        token = request.headers.get("X-Session-Token", "")
        if not await desk.authorize(sid, token):
            raise HTTPException(403, "Open your own call or enter the team operator key.")
        return sid

    def own_rows(session: Doc) -> list[Doc]:
        record = session.get("escalation")
        return [inbox_item({**record, "risks": session["risks"], "summary": session["summary"]})] if record else []

    @router.get("/inbox")
    async def inbox(request: Request) -> Doc:
        sid = await scope(request)
        if sid:
            return {"items": own_rows(await desk.get(sid))}
        return {"items": [inbox_item(row) for row in await desk.inbox()]}

    @router.get("/inbox/events")
    async def events(request: Request) -> StreamingResponse:
        sid = await scope(request)
        async def changes() -> AsyncIterator[Doc]:
            if sid:
                async for session in desk.listen(sid):
                    yield {"items": own_rows(session)}
            else:
                async for rows in desk.watch_inbox():
                    yield {"items": [inbox_item(row) for row in rows]}
        return event_stream(changes(), request)

    async def lookup(ref: str, request: Request) -> Doc:
        sid = await scope(request)
        if not sid:
            try:
                row = await desk.escalation_by_reference(ref)
            except KeyError:
                raise HTTPException(404, "Escalation unavailable.") from None
            if not row:
                raise HTTPException(404, "Escalation unavailable.")
            sid = row["sessionId"]
        session = await desk.get(str(sid))
        if (session.get("escalation") or {}).get("reference") != ref:
            raise HTTPException(404, "Escalation unavailable.")
        return session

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
