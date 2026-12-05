"""Native Gemini audio transport for the browser and signed Twilio Media Streams."""

import asyncio
import audioop
import base64
import binascii
import contextlib
import json
import os
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit
from xml.etree import ElementTree as ET

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from google import genai
from google.genai import types
from google.genai.live import AsyncSession
from starlette.datastructures import ImmutableMultiDict
from starlette.websockets import WebSocketState
from twilio.request_validator import RequestValidator  # type: ignore[import-untyped]
from vylkor_mcp import TOOLS

from .service import Desk, DeskError
from .storage import Doc

BLOCKED = {"escalated", "supervisor"}
MAX_CALL_SECONDS = 280
VOICE_PROMPT = (
    "You are Vylkor Desk, supporting homeowners, storefront staff, and hands-free field "
    "technicians in noisy Indian homes and repair sites. Mirror the caller's language and "
    "code-switching in Hindi, Tamil, Telugu, Kannada, Malayalam, Marathi, Gujarati, Bengali, "
    "Punjabi, Odia, Assamese and English. Use short natural turns and stop when interrupted. "
    "Clarify unclear speech, appliance identity, and the exact timing in Asia/Kolkata. "
    "Retrieve warranty and SOP sources before offering advice. Ask permission before resetting "
    "a device or booking a visit. Never instruct someone to open energized equipment or "
    "perform hazardous repairs. Hand off hazards, refunds above INR 5000 and sustained anger. "
    "Only describe an action as complete when its tool returns a successful receipt. "
    "Distinguish simulated and provider actions. Do not invent customer addresses or email."
)


def _vertex() -> bool:
    return os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in {"1", "true", "yes"}


def voice_configured() -> bool:
    if _vertex():
        return bool(os.getenv("GOOGLE_CLOUD_PROJECT") and os.getenv("GOOGLE_CLOUD_LOCATION"))
    return bool(os.getenv("GEMINI_API_KEY"))


@asynccontextmanager
async def _connect_gemini(dialect: str) -> AsyncIterator[AsyncSession]:
    if _vertex():
        client = genai.Client(vertexai=True, project=os.environ["GOOGLE_CLOUD_PROJECT"],
                              location=os.environ["GOOGLE_CLOUD_LOCATION"])
        default_model = "gemini-live-2.5-flash-native-audio"
    else:
        client = genai.Client(vertexai=False, api_key=os.environ["GEMINI_API_KEY"])
        default_model = "gemini-3.8-live"
    declarations = [types.FunctionDeclaration(name=name, description=spec["description"],
                                               parameters_json_schema=spec["parameters"])
                    for name, spec in TOOLS.items()]
    config = types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO], input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        system_instruction=f"{VOICE_PROMPT} Preferred language selection: {dialect}.",
        tools=[types.Tool(function_declarations=declarations)],
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(disabled=True),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
        ),
    )
    async with client.aio as api:
        async with api.live.connect(model=os.getenv("GEMINI_LIVE_MODEL") or default_model, config=config) as live:
            yield live


class CallEnded(Exception):
    """A normal disconnect, policy handoff, or end of a provider session."""


class AudioChannel:
    def __init__(self, ws: WebSocket, stream_sid: str | None = None):
        self.ws = ws
        self.stream_sid = stream_sid
        self.up_state: Any = None
        self.down_state: Any = None
        self.send_lock = asyncio.Lock()

    async def control(self, kind: str, **payload: Any) -> None:
        async with self.send_lock:
            if self.stream_sid:
                if kind in {"clear", "handoff"}:
                    self.down_state = None
                    await self.ws.send_json({"event": "clear", "streamSid": self.stream_sid})
            else:
                await self.ws.send_json({"type": kind, **payload})

    async def output(self, pcm24: bytes) -> None:
        async with self.send_lock:
            if self.stream_sid:
                pcm8, self.down_state = audioop.ratecv(pcm24, 2, 1, 24000, 8000, self.down_state, 1, 2)
                await self.ws.send_json({"event": "media", "streamSid": self.stream_sid,
                                         "media": {"payload": base64.b64encode(audioop.lin2ulaw(pcm8, 2)).decode()}})
            else:
                await self.ws.send_bytes(pcm24)

    async def next_input(self) -> tuple[str, bytes]:
        message = await self.ws.receive()
        if message["type"] == "websocket.disconnect":
            raise CallEnded
        data = message.get("bytes")
        if data is not None:
            if self.stream_sid or not (0 < len(data) <= 6400) or len(data) % 2:
                raise ValueError("Invalid audio frame")
            return "audio", data
        raw = message.get("text", "")
        if len(raw) > 16000:
            raise ValueError("Oversized message")
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise ValueError("Invalid message")
        if self.stream_sid:
            if event.get("streamSid") != self.stream_sid:
                raise ValueError("Stream mismatch")
            kind = event.get("event")
            if kind == "stop":
                raise CallEnded
            if kind == "media" and event.get("media", {}).get("track", "inbound") == "inbound":
                ulaw = base64.b64decode(event["media"]["payload"], validate=True)
                if not (0 < len(ulaw) <= 1600):
                    raise ValueError("Invalid media frame")
                pcm8 = audioop.ulaw2lin(ulaw, 2)
                pcm16, self.up_state = audioop.ratecv(pcm8, 2, 1, 8000, 16000, self.up_state)
                return "audio", pcm16
            return "ignore", b""
        if event.get("type") not in {"interrupt", "end_input", "stop"}:
            raise ValueError("Unknown voice control")
        if event["type"] == "stop":
            raise CallEnded
        return event["type"], b""


class Bridge:
    def __init__(self, service: Desk, sid: str, channel: AudioChannel, live: AsyncSession):
        self.service, self.sid, self.channel, self.live = service, sid, channel, live
        self.turn = 0
        self.speaking = False
        self.playing = False
        self.suppress = False
        self.cleared = False
        self.caller = ""
        self.final_input = False
        self.agent: list[str] = []
        self.last_voiced: float | None = None
        self.awaiting_audio = False
        self.silent_samples = 0
        self.leading: deque[bytes] = deque(maxlen=3)
        self.canceled: set[str] = set()
        self.results: dict[str, Doc] = {}

    async def clear(self) -> None:
        self.playing = False
        if not self.cleared:
            self.cleared = True
            await self.channel.control("clear")
            await self.service.interrupt(self.sid)

    async def end_input(self) -> None:
        if self.speaking:
            self.speaking = False
            self.awaiting_audio = True
            await self.live.send_realtime_input(activity_end=types.ActivityEnd())

    async def audio_in(self, data: bytes) -> None:
        voiced = audioop.rms(data, 2) >= 550
        if not self.speaking and not voiced:
            self.leading.append(data)
            return
        if voiced:
            self.last_voiced = time.monotonic()
            self.silent_samples = 0
        else:
            self.silent_samples += len(data) // 2
        if not self.speaking:
            self.speaking = True
            self.turn += 1
            self.caller = ""
            self.final_input = False
            self.awaiting_audio = False
            if self.playing:
                self.suppress = True
                await self.clear()
            await self.live.send_realtime_input(activity_start=types.ActivityStart())
            data = b"".join(self.leading) + data
            self.leading.clear()
        await self.live.send_realtime_input(audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000"))
        if self.silent_samples >= 3200:
            await self.end_input()

    async def read_caller(self) -> None:
        while True:
            kind, data = await self.channel.next_input()
            if kind == "audio":
                await self.audio_in(data)
            elif kind == "end_input":
                await self.end_input()
            elif kind == "interrupt":
                if self.playing:
                    self.suppress = True
                await self.clear()

    async def handoff(self) -> None:
        await self.channel.control("handoff", message="Agent paused. Your call summary is ready for the supervisor.")
        raise CallEnded

    async def watch_policy(self) -> None:
        while True:
            await asyncio.sleep(1)
            if (await self.service.get(self.sid))["status"] in BLOCKED:
                await self.handoff()

    async def store_agent(self) -> None:
        if self.agent:
            text = "".join(self.agent).strip()
            self.agent.clear()
            if text:
                await self.service.agent_text(self.sid, text[:8000])

    async def transcript(self, value: types.Transcription | None, interim: bool = False) -> None:
        if not value:
            return
        if interim or value.finished is False:
            self.final_input = False
        if value.text:
            if interim:
                text = value.text  # interim hypotheses can revise the full prefix
            else:
                self.caller += value.text
                text = self.caller
            if len(text) > 2400:
                raise ValueError("Spoken turn exceeds the policy evaluation limit")
            snapshot = await self.service.input_text(self.sid, text, turn_id=f"voice-{self.turn}")
            if snapshot["status"] in BLOCKED:
                await self.handoff()
        # Current Gemini uses a separate interim event for provisional text. Older
        # native-audio models may explicitly mark individual input chunks unfinished.
        if not interim and self.caller and (value.finished is True or (value.finished is None and not self.speaking)):
            self.final_input = True

    async def tool_calls(self, calls: list[types.FunctionCall]) -> None:
        responses = []
        for call in calls:
            if call.id and call.id in self.results:
                result = self.results[call.id]
            elif call.id and call.id in self.canceled:
                result = {"error": "Caller interrupted this request."}
            elif self.turn == 0 or self.speaking or not self.final_input or not self.caller.strip():
                result = {"error": "Await a policy-checked caller transcript; ask the caller to confirm."}
            elif call.name is None or call.name not in TOOLS:
                result = {"error": "Unknown tool."}
            else:
                if (await self.service.get(self.sid))["status"] in BLOCKED:
                    await self.handoff()
                try:
                    result = await self.service.invoke(self.sid, call.name, dict(call.args or {}))
                except (ValueError, RuntimeError, HTTPException, DeskError):
                    if (await self.service.get(self.sid))["status"] in BLOCKED:
                        await self.handoff()
                    result = {"error": "Action declined or unverified. Check the execution console."}
                if call.id:
                    self.results[call.id] = result
            responses.append(types.FunctionResponse(id=call.id, name=call.name, response=result))
        if responses:
            await self.live.send_tool_response(function_responses=responses)

    async def handle(self, msg: types.LiveServerMessage) -> None:
        received_at = time.monotonic()
        content = msg.server_content
        if content:
            await self.transcript(getattr(content, "interim_input_transcription", None), interim=True)
            await self.transcript(content.input_transcription)
            if content.interrupted:
                await self.clear()
                await self.store_agent()
                self.suppress = False
            if content.output_transcription and content.output_transcription.text and not self.suppress:
                self.agent.append(content.output_transcription.text)
            parts = content.model_turn.parts if content.model_turn else []
            for part in parts or []:
                audio = part.inline_data
                if (not audio or not audio.data or not (audio.mime_type or "").startswith("audio/pcm")
                        or self.speaking or self.suppress or content.interrupted):
                    continue
                if not self.playing:
                    await self.channel.control("audio_start")
                    self.playing, self.cleared = True, False
                if self.awaiting_audio and self.last_voiced is not None:
                    # Timestamp at receipt, before browser playback, Firestore writes or any network send.
                    ms = max(0, round((received_at - self.last_voiced) * 1000))
                    self.awaiting_audio = False
                    await self.channel.output(audio.data)
                    await self.channel.control("latency", ms=ms)
                    await self.service.latency(self.sid, ms)
                else:
                    await self.channel.output(audio.data)
            if content.turn_complete:
                await self.store_agent()
                self.suppress, self.playing = False, False
        if msg.tool_call_cancellation:
            self.canceled.update(msg.tool_call_cancellation.ids or [])
        if msg.tool_call:
            await self.tool_calls(msg.tool_call.function_calls or [])

    async def read_model(self) -> None:
        while True:
            received = False
            async for msg in self.live.receive():
                received = True
                await self.handle(msg)
            if not received:
                raise CallEnded

    async def run(self) -> None:
        tasks = [asyncio.create_task(coro) for coro in (self.read_caller(), self.read_model(), self.watch_policy())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with contextlib.suppress(DeskError):  # A handoff already closed the agent transcript.
                await self.store_agent()


def _twilio_config() -> tuple[str, RequestValidator, str]:
    origin = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    parsed = urlsplit(origin)
    token, account = os.getenv("TWILIO_AUTH_TOKEN"), os.getenv("TWILIO_ACCOUNT_SID")
    if (not token or not account or parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise HTTPException(503, "Twilio requires a public HTTPS origin, account SID and auth token.")
    return origin, RequestValidator(token), account


def _xml(root: ET.Element) -> Response:
    return Response(ET.tostring(root, encoding="utf-8"), media_type="application/xml")


async def _safe_close(ws: WebSocket, code: int = 1000) -> None:
    if ws.application_state == WebSocketState.CONNECTED:
        with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect):
            await ws.close(code=code)


async def _notice(channel: AudioChannel, message: str) -> None:
    with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect):
        await channel.control("error", message=message)


async def _session(service: Desk, channel: AudioChannel, sid: str, token: str) -> None:
    if not sid or not token or not await service.authorize(sid, token):
        await _notice(channel, "Voice session access denied.")
        await _safe_close(channel.ws, 1008)
        return
    snapshot = await service.get(sid)
    if snapshot["mode"] != "live" or snapshot["status"] != "ready":
        await _notice(channel, "Create a new live voice session to start streaming.")
        await _safe_close(channel.ws, 1008)
        return
    if not voice_configured():
        await _notice(channel, "Gemini Live is unconfigured. Use the sandbox demo or configure server credentials.")
        await _safe_close(channel.ws, 1013)
        return
    if not await service.start_voice(sid):
        await _notice(channel, "This call is already active or has ended.")
        await _safe_close(channel.ws, 1008)
        return
    try:
        async with asyncio.timeout(MAX_CALL_SECONDS):
            async with _connect_gemini(snapshot["dialect"]) as live:
                await channel.control("ready")
                await Bridge(service, sid, channel, live).run()
    except (CallEnded, WebSocketDisconnect):
        pass
    except TimeoutError:
        await _notice(channel, "The prototype call reached its time limit.")
    except Exception:
        # Do not return raw provider errors (may include credentials, caller details or provider URLs).
        await _notice(channel, "Live voice stopped. Check Gemini credentials, model availability and session status.")
    finally:
        await _safe_close(channel.ws)
        await service.end_voice(sid)


async def _small_json(ws: WebSocket) -> Doc:
    raw = await asyncio.wait_for(ws.receive_text(), 8)
    if len(raw) > 8000:
        raise ValueError("Oversized handshake")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Invalid handshake")
    return value


def make_voice_router(service: Desk) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/voice")
    async def browser(ws: WebSocket) -> None:
        await ws.accept()
        channel = AudioChannel(ws)
        try:
            auth = await _small_json(ws)
            if (auth.get("type") != "auth" or not isinstance(auth.get("sessionId"), str)
                    or not isinstance(auth.get("token"), str)):
                raise ValueError("Missing session authorization")
            await _session(service, channel, auth["sessionId"], auth["token"])
        except (TimeoutError, ValueError, KeyError, TypeError, WebSocketDisconnect):
            await _notice(channel, "Invalid voice session handshake.")
            await _safe_close(ws, 1008)

    @router.post("/api/twilio/voice")
    async def telephone(request: Request) -> Response:
        origin, validator, account = _twilio_config()
        if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
            raise HTTPException(415, "Expected a signed Twilio form.")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 16384:
                raise HTTPException(413, "Twilio form exceeds the size limit.")
        try:
            form = ImmutableMultiDict[str, str](parse_qsl(body.decode(), keep_blank_values=True, max_num_fields=160))
        except (ValueError, UnicodeDecodeError) as err:
            raise HTTPException(400, "Invalid Twilio form.") from err
        exact_url = origin + request.url.path + ("?" + request.url.query if request.url.query else "")
        if (form.get("AccountSid") != account
                or not validator.validate(exact_url, form, request.headers.get("x-twilio-signature", ""))):
            raise HTTPException(403, "Invalid Twilio signature or account.")
        root = ET.Element("Response")
        phase = request.query_params.get("phase")
        if phase in {"after", "brief"}:
            try:
                snapshot = await service.get(request.query_params.get("session", ""))
            except (ValueError, KeyError):
                raise HTTPException(404, "Call session unavailable.")
            if phase == "brief":
                if snapshot["status"] not in BLOCKED:
                    raise HTTPException(409, "Handoff is no longer pending.")
                recent = next((row["text"] for row in reversed(snapshot["transcript"])
                               if row["speaker"] == "caller"), "")
                ET.SubElement(root, "Say").text = (
                    f"Vylkor Desk handoff. {snapshot['summary'][:450]}. "
                    f"The caller last said: {recent[:180]}. "
                    f"{len(snapshot['actions'])} tool actions are recorded. Connecting you now."
                )
                return _xml(root)
            if snapshot["status"] in BLOCKED:
                number = os.getenv("TWILIO_SUPERVISOR_NUMBER", "")
                if re.fullmatch(r"\+[1-9]\d{6,14}", number):
                    ET.SubElement(root, "Say").text = "Please hold while I connect you to a supervisor."
                    dial = ET.SubElement(root, "Dial", timeout="25", answerOnBridge="true")
                    query = urlencode({"phase": "brief", "session": snapshot["id"]})
                    ET.SubElement(dial, "Number", url=f"{origin}/api/twilio/voice?{query}", method="POST").text = number
                else:
                    ET.SubElement(root, "Say").text = "Your case has been flagged for supervisor follow-up."
            ET.SubElement(root, "Hangup")
            return _xml(root)
        allowed = {n.strip() for n in os.getenv("TWILIO_ALLOWED_CALLERS", "").split(",") if n.strip()}
        if allowed and form.get("From") not in allowed:
            ET.SubElement(root, "Reject", reason="rejected")
            return _xml(root)
        if not voice_configured():
            raise HTTPException(503, "Gemini Live is unconfigured.")
        new = await service.create(dialect="AUTO", live=True)
        ET.SubElement(root, "Say").text = (
            "Welcome to Vylkor Desk. Your call is transcribed for support. "
            "Please tell me which appliance you need help with."
        )
        media = ET.SubElement(ET.SubElement(root, "Connect"), "Stream", url="wss" + origin[5:] + "/ws/twilio")
        for name, value in (("session", new["id"]), ("access", new["accessToken"]), ("call", form.get("CallSid", ""))):
            ET.SubElement(media, "Parameter", name=name, value=str(value))
        query = urlencode({"phase": "after", "session": new["id"]})
        ET.SubElement(root, "Redirect", method="POST").text = f"{origin}/api/twilio/voice?{query}"
        return _xml(root)

    @router.websocket("/ws/twilio")
    async def media(ws: WebSocket) -> None:
        try:
            origin, validator, account = _twilio_config()
        except HTTPException:
            await ws.close(code=1008)
            return
        # Twilio deployments can sign the WSS URI or the HTTPS upgrade URL and
        # may append a slash. All candidates are anchored to our configured origin.
        urls = [scheme + origin[5:] + "/ws/twilio" + suffix
                for scheme in ("https", "wss") for suffix in ("", "/")]
        signature = ws.headers.get("x-twilio-signature", "")
        if ws.url.query or not signature or not any(validator.validate(url, {}, signature) for url in urls):
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            start = await _small_json(ws)
            if start.get("event") == "connected":
                start = await _small_json(ws)
            info = start.get("start", {})
            fmt = info.get("mediaFormat", {})
            params = info.get("customParameters", {})
            stream_sid = info.get("streamSid")
            if (start.get("event") != "start" or not stream_sid or not isinstance(stream_sid, str)
                    or info.get("accountSid") != account or not info.get("callSid")
                    or params.get("call") != info["callSid"] or fmt.get("encoding") != "audio/x-mulaw"
                    or fmt.get("sampleRate") != 8000 or fmt.get("channels") != 1):
                raise ValueError("Invalid Twilio stream")
            await _session(service, AudioChannel(ws, stream_sid), params.get("session", ""), params.get("access", ""))
        except (TimeoutError, ValueError, KeyError, TypeError, AttributeError, binascii.Error, WebSocketDisconnect):
            await _safe_close(ws, 1008)

    return router
