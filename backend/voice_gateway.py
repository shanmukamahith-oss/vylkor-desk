"""Lightweight entry points. Load Gemini SDK on the first voice socket."""
import os
from fastapi import APIRouter, WebSocket
from .conference import conference_router
from .service import Desk


def _vertex() -> bool:
    return os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in {"1", "true", "yes"}


def voice_configured() -> bool:
    if _vertex():
        return bool(os.getenv("GOOGLE_CLOUD_PROJECT") and (os.getenv("VYLKOR_VERTEX_LOCATION") or os.getenv("GOOGLE_CLOUD_LOCATION")))
    return bool(os.getenv("GEMINI_API_KEY"))


def make_voice_router(service: Desk) -> APIRouter:
    router = APIRouter()
    @router.websocket("/ws/voice")
    async def browser(ws: WebSocket) -> None:
        from .voice import serve_browser
        await serve_browser(service, ws)
    router.include_router(conference_router(service))
    return router
