
import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import Annotated, Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.base import RequestResponseEndpoint

from .service import Desk, DeskError
from .storage import Doc, Store, configured_store
from .connectivity import ConnectorStatus, judge_enabled, reserve_judge_call
from .supervisor import event_stream, operator, supervisor_router
from .voice import make_voice_router, voice_configured

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env", override=False)
DIALECTS = {"AUTO", "HINGLISH", "TANGLISH", "HINDI", "TAMIL", "TELUGU", "KANNADA", "MALAYALAM",
            "MARATHI", "GUJARATI", "BENGALI", "PUNJABI", "ODIA", "ASSAMESE", "ENGLISH"}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewCall(Body):
    dialect: str = Field(default="AUTO", min_length=1, max_length=20)
    live: bool = False
    judge: bool = False


class Demo(Body):
    scenario: Literal["golden", "escalation"]


class Message(Body):
    text: str = Field(min_length=1, max_length=2000)


def create_app(store: Store | None = None, demo_delay: float = .36) -> FastAPI:
    desk = Desk(store if store is not None else configured_store(), demo_delay)
    workers: set[asyncio.Task[None]] = set()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)

    api = FastAPI(title="Vylkor Desk", version="1.0.0", lifespan=lifespan)
    api.state.desk = desk
    connector_status = ConnectorStatus(desk.store)

    @api.get("/api/connectors")
    async def connectors() -> Doc:
        return await connector_status.report()

    @api.exception_handler(DeskError)
    async def desk_error(_: Request, exc: DeskError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @api.middleware("http")
    async def privacy_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
        res = await call_next(request)
        res.headers["Referrer-Policy"] = "no-referrer"
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Permissions-Policy"] = "microphone=(self), camera=()"
        if request.url.path.startswith("/api/"):
            res.headers["Cache-Control"] = "no-store"
        return res

    async def owner(session_id: str, request: Request) -> str:
        token = request.headers.get("X-Session-Token") or request.cookies.get("vylkor_owner", "")
        if not await desk.authorize(session_id, token):
            raise HTTPException(404, "Session unavailable or session access expired.")
        return session_id

    @api.get("/api/health")
    async def health() -> Doc:
        return dict(ok=True, storage=desk.store.name, voice="configured" if voice_configured() else "unconfigured",
                    connectors="configured" if os.getenv("VYLKOR_CONNECTORS") == "live" else "sandbox")

    @api.post("/api/sessions", status_code=201)
    async def new_call(body: NewCall, request: Request, response: Response) -> Doc:
        dialect = body.dialect.upper()
        if dialect not in DIALECTS:
            raise HTTPException(422, "Unknown dialect.")
        if body.live:
            if not voice_configured():
                raise HTTPException(503, "Gemini Live credentials are required for microphone calls.")
            required = os.getenv("VYLKOR_OPERATOR_SECRET") or os.getenv("VYLKOR_LIVE_ACCESS_KEY", "")
            if body.judge:
                if not judge_enabled(desk.store):
                    raise HTTPException(503, "Public judge calls are unavailable.")
                await reserve_judge_call(desk.store)
            elif os.getenv("K_SERVICE") and not required:
                raise HTTPException(403, "The operator must enable access to live calls.")
            elif required and not operator(request):
                raise HTTPException(403, "Enter the live operator key.")
        elif body.judge:
            raise HTTPException(422, "A judge call requires live mode.")
        session = await desk.create(dialect, body.live)
        if body.judge:
            await desk.change(session["id"], lambda doc: doc.update(judge=True))
            session["judge"] = True
        response.set_cookie("vylkor_owner", session["accessToken"], max_age=86400, httponly=True, samesite="strict",
                            secure=bool(os.getenv("K_SERVICE")) or request.url.scheme == "https",
                            path="/api/sessions/" + session["id"])
        return session

    @api.get("/api/sessions/{session_id}")
    async def read_call(session_id: Annotated[str, Depends(owner)]) -> Doc:
        return await desk.advance(session_id)

    @api.post("/api/sessions/{session_id}/demo")
    async def run_demo(body: Demo, session_id: Annotated[str, Depends(owner)]) -> Doc:
        started = await desk.start_demo(session_id, body.scenario)
        async def drive() -> None:
            while (await desk.advance(session_id))["status"] == "active":
                await asyncio.sleep(max(.05, desk.demo_delay))
        task = asyncio.create_task(drive())
        workers.add(task)
        task.add_done_callback(workers.discard)
        return started

    @api.post("/api/sessions/{session_id}/message")
    async def message(body: Message, session_id: Annotated[str, Depends(owner)]) -> Doc:
        return await desk.message(session_id, body.text)

    @api.post("/api/sessions/{session_id}/takeover")
    async def take_over(session_id: Annotated[str, Depends(owner)]) -> Doc:
        return await desk.takeover(session_id)

    @api.get("/api/sessions/{session_id}/events")
    async def events(request: Request, session_id: Annotated[str, Depends(owner)]) -> StreamingResponse:
        await desk.advance(session_id)
        def terminal(doc: Doc) -> bool:
            return doc["status"] in {"completed", "resolved"} or (
                doc["mode"] == "sandbox" and request.query_params.get("follow") != "true"
                and doc["status"] in {"ready", "escalated", "supervisor"})
        return event_stream(desk.listen(session_id), request, terminal)

    @api.get("/api/sessions/{session_id}/slides")
    async def slides(session_id: Annotated[str, Depends(owner)]) -> Doc:
        return await desk.slides(session_id)

    @api.get("/api/sessions/{session_id}/slides/export", response_class=HTMLResponse)
    async def export(session_id: Annotated[str, Depends(owner)]) -> HTMLResponse:
        deck = await desk.slides(session_id)
        title = escape(deck["title"])
        pages = "".join("<section><small>VYLKOR DESK &nbsp; / &nbsp; OPERATIONS</small><h1>" + escape(s["title"])
                        + "</h1><ul>" + "".join("<li>" + escape(b) + "</li>" for b in s["bullets"])
                        + "</ul></section>" for s in deck["slides"])
        content = ("<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                   f"<title>{title}</title><style>body{{margin:0;background:#eaf0f5;color:#162b43;font:20px system-ui}}"
                   "section{box-sizing:border-box;min-height:90vh;margin:4vh auto;padding:8vw;background:white;max-width:1100px;"
                   "border-top:6px solid #266852;break-after:page}h1{font-size:clamp(2rem,5vw,4rem)}li{margin:1em 0}"
                   "small{font-size:13px;letter-spacing:.14em}@media print{section{margin:0;min-height:80vh}}</style>"
                   f"<main>{pages}</main></html>")
        return HTMLResponse(content, headers={"Content-Disposition": 'attachment; filename="vylkor-weekly-operations.html"'})

    api.include_router(supervisor_router(desk))
    api.include_router(make_voice_router(desk))
    dist = ROOT / "frontend" / "dist"
    if dist.is_dir():
        api.mount("/", StaticFiles(directory=dist, html=True), name="console")
    else:
        @api.get("/", include_in_schema=False)
        async def build_hint() -> JSONResponse:
            return JSONResponse({"detail": "Build frontend with npm ci and npm run build, then restart the server."}, 503)
    return api


app = create_app()
