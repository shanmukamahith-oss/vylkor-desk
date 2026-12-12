import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import os
import re
from html import escape
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.base import RequestResponseEndpoint

from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .field_ops import ops_router
from .fcr_receipts import receipt_router
from .devices import device_bearer_request, device_router
from .phone import phone_router
from .service import Desk, DeskError
from .storage import Doc, Store, configured_store
from .connectivity import ConnectorStatus, reserve_customer_call
from .customer_auth import auth_router, identity_from_connection, read, verify_csrf
from .supervisor import event_stream, supervisor_router
from .voice_gateway import make_voice_router, voice_configured

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env", override=False)
DIALECTS = {"AUTO", "HINGLISH", "TANGLISH", "HINDI", "TAMIL", "TELUGU", "KANNADA", "MALAYALAM",
            "MARATHI", "GUJARATI", "BENGALI", "PUNJABI", "ODIA", "ASSAMESE", "ENGLISH"}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewCall(Body):
    dialect: str = Field(default="AUTO", min_length=1, max_length=20)


class Message(Body):
    text: str = Field(min_length=1, max_length=2000)


def create_app(store: Store | None = None) -> FastAPI:
    desk = Desk(store if store is not None else configured_store())
    # FastMCP discovery and its session manager are only needed on the telephone route.
    # The owning task enters and exits its own cancellation scope, even during shutdown.
    manager: asyncio.Task[None] | None = None
    ready: asyncio.Future[ASGIApp] | None = None
    closing = asyncio.Event()

    async def run_mcp(result: asyncio.Future[ASGIApp]) -> None:
        try:
            from .phone_mcp import phone_mcp
            server, endpoint = phone_mcp(desk)
            async with server.session_manager.run():
                result.set_result(endpoint)
                await closing.wait()
        except Exception as exc:
            if not result.done():
                result.set_exception(exc)
            else:
                raise

    async def serve_mcp(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal manager, ready
        if ready is None or (manager is not None and manager.done()):
            ready = asyncio.get_running_loop().create_future()
            manager = asyncio.create_task(run_mcp(ready))
        endpoint = await asyncio.shield(ready)
        await endpoint(scope, receive, send)

    class McpEndpoint:
        # Starlette routes ASGI instances directly, while function endpoints receive Request.
        __call__ = staticmethod(serve_mcp)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        closing.set()
        if manager is not None:
            await manager

    api = FastAPI(title="Vylkor Desk", version="2.1.0", lifespan=lifespan)
    for path in ("/mcp", "/mcp/"):
        api.router.routes.append(Route(path, endpoint=McpEndpoint()))
    api.include_router(receipt_router(desk.store))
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
        canonical = os.getenv("VYLKOR_CANONICAL_ORIGIN", "").rstrip("/")
        if (canonical and request.method in {"GET", "HEAD"} and
                request.url.path in {"/", "/admin", "/technician", "/device-node", "/schedule", "/callbacks"} and
                re.fullmatch(r"https://vylkor-desk-[0-9]+\.[a-z]+-[a-z]+[0-9]\.run\.app", canonical) and
                str(request.base_url).rstrip("/") != canonical):
            suffix = "?" + request.url.query if request.url.query else ""
            return RedirectResponse(canonical + request.url.path + suffix, 307, headers={"Cache-Control": "no-store"})
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.url.path.startswith("/api/") and not device_bearer_request(request):
            try:
                verify_csrf(request)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers={"Cache-Control": "no-store"})
        res = await call_next(request)
        res.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
        res.headers["Permissions-Policy"] = 'microphone=(self), geolocation=(self), camera=(), identity-credentials-get=(self "https://accounts.google.com")'
        if request.url.path.startswith("/api/") or request.url.path.rstrip("/") == "/mcp":
            res.headers["Cache-Control"] = "no-store"
        return res

    async def owner(session_id: str, request: Request) -> str:
        identity = await identity_from_connection(request, desk.store)
        token = request.headers.get("X-Session-Token", "")
        if not await desk.authorize(session_id, token):
            raise HTTPException(404, "Session unavailable.")
        session = await desk.store.get(session_id)
        if session.get("customerUid") != identity["uid"]:
            raise HTTPException(404, "Session unavailable.")
        return session_id

    @api.get("/healthz", include_in_schema=False)
    @api.get("/api/health")
    async def health() -> Doc:
        return dict(ok=True, storage=desk.store.name, voice="configured" if voice_configured() else "unconfigured",
                    connectors="configured" if os.getenv("VYLKOR_CONNECTORS") == "live" else "unconfigured")

    @api.post("/api/sessions", status_code=201)
    async def new_call(body: NewCall, request: Request) -> Doc:
        dialect = body.dialect.upper()
        if dialect not in DIALECTS:
            raise HTTPException(422, "Unknown dialect.")
        identity = await identity_from_connection(request, desk.store)
        profile = await read(desk.store, "users", identity["uid"])
        if not profile or not profile.get("phone") or not profile.get("address"):
            raise HTTPException(409, "Complete your service profile before starting a call.")
        if not voice_configured():
            raise HTTPException(503, "The voice service is temporarily unavailable.")
        await reserve_customer_call(desk.store, check_only=True)
        return await desk.create(dialect, live=True, customer_profile={**profile, "uid": identity["uid"], "email": identity["email"]})

    @api.post("/api/me/escalations/{reference}/rejoin")
    async def rejoin(reference: str, request: Request) -> Doc:
        identity = await identity_from_connection(request, desk.store)
        return await desk.rejoin(reference, identity["uid"])

    @api.get("/api/sessions/{session_id}")
    async def read_call(session_id: Annotated[str, Depends(owner)]) -> Doc:
        return await desk.get(session_id)

    @api.post("/api/sessions/{session_id}/message")
    async def message(body: Message, session_id: Annotated[str, Depends(owner)]) -> Doc:
        return await desk.message(session_id, body.text)

    @api.get("/api/sessions/{session_id}/events")
    async def events(request: Request, session_id: Annotated[str, Depends(owner)]) -> StreamingResponse:
        def terminal(doc: Doc) -> bool:
            return doc["status"] in {"completed", "resolved"}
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

    @api.get("/visits/{reference}", response_class=HTMLResponse)
    async def visit(reference: str) -> HTMLResponse:
        if not re.fullmatch(r"VD-[A-F0-9]{12,32}", reference):
            raise HTTPException(404, "Visit unavailable.")
        try:
            record = await desk.store.public_visit(reference)
        except KeyError:
            raise HTTPException(404, "Visit unavailable.") from None
        if not record:
            raise HTTPException(404, "Visit unavailable.")
        info = " ".join(escape(str(record.get(k) or "")) for k in ("status", "slot"))
        page = ("<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                "<title>Visit confirmation · Vylkor Desk</title><link rel=stylesheet href=/information.css><main>"
                f"<h1>Visit confirmation</h1><p>{escape(reference)}</p><p>{info}</p><a href='/'>Open Vylkor Desk</a></main></html>")
        return HTMLResponse(page, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})

    api.include_router(ops_router(desk))
    api.include_router(phone_router(desk))
    api.include_router(device_router(desk.store))
    api.include_router(auth_router(desk.store))
    api.include_router(supervisor_router(desk))
    api.include_router(make_voice_router(desk))
    dist = ROOT / "frontend" / "dist"
    if dist.is_dir():
        @api.get("/technician", include_in_schema=False)
        @api.get("/admin", include_in_schema=False)
        @api.get("/schedule", include_in_schema=False)
        @api.get("/callbacks", include_in_schema=False)
        @api.get("/device-node", include_in_schema=False)
        async def device_node_page() -> FileResponse:
            return FileResponse(dist / "index.html")
        api.mount("/", StaticFiles(directory=dist, html=True), name="console")
    else:
        @api.get("/", include_in_schema=False)
        async def build_hint() -> JSONResponse:
            return JSONResponse({"detail": "Build frontend with npm ci and npm run build, then restart the server."}, 503)
    return api


app = create_app()
