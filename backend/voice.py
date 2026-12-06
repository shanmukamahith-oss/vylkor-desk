"""Native Gemini audio transport for the browser and signed Twilio Media Streams."""

import asyncio
import audioop
import base64
import binascii
import contextlib
import hashlib
import json
import io
import shutil
import subprocess
import tempfile
import unicodedata
import wave
import os
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import UTC, datetime
from zoneinfo import ZoneInfo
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
    "For a request to send a technician, ask only for the missing appliance or visit time, "
    "then call book_service_visit with the appliance and the requested ISO slot. "
    "For an explicit human handoff call escalate_to_supervisor. Never request the same action twice. "
    "Distinguish simulated and provider actions. Do not invent customer addresses or email. "
    "After a tool response, speak only its server-authored confirmation verbatim, including the "
    "ticket and actual time. On failures explain that completion could not be verified. "
    "When greeting a caller say exactly 'Hello! How can I help you today?' or its listed local opening. "
    "For an ambiguous issue ask 'Which appliance needs service?' or 'What problem are you seeing?'."
)


# Native audio may be released only when the complete provider transcript matches
# a non-transactional sentence below or a receipt that THIS turn actually earned.
# Unrecognized, incomplete or overlong generations use our own spoken response.
OPENINGS = {
    "ENGLISH": "Hello! How can I help you today?",
    "HINGLISH": "Namaste! Aapko kis appliance mein help chahiye?",
    "TANGLISH": "Vanakkam! Endha appliance-ku help venum?",
    "HINDI": "नमस्ते! किस उपकरण में मदद चाहिए?",
    "TAMIL": "வணக்கம்! எந்த சாதனத்தில் உதவி வேண்டும்?",
    "TELUGU": "నమస్కారం! ఏ పరికరంలో సహాయం కావాలి?",
    "KANNADA": "ನಮಸ್ಕಾರ! ಯಾವ ಉಪಕರಣಕ್ಕೆ ಸಹಾಯ ಬೇಕು?",
    "MALAYALAM": "നമസ്കാരം! ഏത് ഉപകരണത്തിനാണ് സഹായം വേണ്ടത്?",
    "MARATHI": "नमस्कार! कोणत्या उपकरणासाठी मदत हवी आहे?",
    "GUJARATI": "નમસ્તે! કયા ઉપકરણ માટે મદદ જોઈએ છે?",
    "BENGALI": "নমস্কার! কোন যন্ত্রের জন্য সাহায্য লাগবে?",
    "PUNJABI": "ਸਤ ਸ੍ਰੀ ਅਕਾਲ! ਕਿਸ ਉਪਕਰਣ ਲਈ ਮਦਦ ਚਾਹੀਦੀ ਹੈ?",
    "ODIA": "ନମସ୍କାର! କେଉଁ ଉପକରଣ ପାଇଁ ସାହାଯ୍ୟ ଦରକାର?",
    "ASSAMESE": "নমস্কাৰ! কোনটো সঁজুলিৰ বাবে সহায় লাগে?",
}
QUESTIONS = (
    "Which appliance needs service?", "What problem are you seeing?", "What time would work for you?",
    "When would you like a technician to visit?", "Do you want me to book a technician?",
    "May I reset the appliance?", "Could you please repeat that?", "How can I help?",
    "Hello!", "Hello! How can I help you?", "How can I help you today?",
)
FAILURE = "I could not verify that action. There is no confirmed result to announce."
WAITING = "Your call is still open. I am waiting for a supervisor and listening for any further details."


def _words(text: str) -> str:
    # Only punctuation and spacing vary. Digits, diacritics and identifiers remain significant.
    return " ".join("".join(ch if (ch.isalnum() or unicodedata.category(ch).startswith("M")) else " "
                            for ch in unicodedata.normalize("NFC", text).casefold()).split())


SAFE_NATIVE = {_words(phrase) for phrase in (*OPENINGS.values(), *QUESTIONS)}


def _trusted_pcm(text: str) -> bytes:
    """Render vetted, server-owned text into 24 kHz PCM for either transport."""
    if engine := shutil.which("espeak-ng"):
        lang = "en"
        for script, choice in (("DEVANAGARI", "hi"), ("TAMIL", "ta"), ("TELUGU", "te"),
                               ("BENGALI", "bn"), ("GUJARATI", "gu"), ("KANNADA", "kn"),
                               ("MALAYALAM", "ml"), ("GURMUKHI", "pa"), ("ORIYA", "or")):
            if any(script in unicodedata.name(ch, "") for ch in text):
                lang = choice
                break
        result = subprocess.run([engine, "--stdout", "--stdin", "-v", lang, "-s", "165"],
                                input=text.encode(), capture_output=True, check=True, timeout=7)
        wave_bytes = result.stdout
    elif shutil.which("say") and shutil.which("afconvert"):
        with tempfile.TemporaryDirectory() as folder:
            phrase, aiff, wav = (Path(folder) / name for name in ("phrase.txt", "output.aiff", "output.wav"))
            phrase.write_text(text)
            subprocess.run(["say", "-o", str(aiff), "-f", str(phrase)], check=True, capture_output=True, timeout=7)
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", str(aiff), str(wav)],
                           check=True, capture_output=True, timeout=5)
            wave_bytes = wav.read_bytes()
    else:
        raise RuntimeError("Local speech renderer unavailable.")
    with wave.open(io.BytesIO(wave_bytes)) as source:
        if source.getsampwidth() != 2 or source.getnchannels() != 1:
            raise ValueError("Local speech renderer returned an unsupported audio format.")
        pcm = source.readframes(source.getframerate() * 90)
        if source.getframerate() != 24000:
            pcm, _ = audioop.ratecv(pcm, 2, 1, source.getframerate(), 24000, None)
    if not pcm:
        raise ValueError("Local speech renderer returned no audio.")
    return bytes(pcm)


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
        system_instruction=(f"{VOICE_PROMPT} Preferred language selection: {dialect}. "
                            f"Opening: {OPENINGS.get(dialect, OPENINGS['ENGLISH'])} "
                            f"India local date and time: {datetime.now(ZoneInfo('Asia/Kolkata')).isoformat(timespec='minutes')}."),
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
                if kind == "clear":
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
        if event.get("type") not in {"interrupt", "end_input", "stop", "ping"}:
            raise ValueError("Unknown voice control")
        if event["type"] == "stop":
            raise CallEnded
        return event["type"], b""


class Bridge:
    def __init__(self, service: Desk, sid: str, channel: AudioChannel, live: AsyncSession, dialect: str = "AUTO"):
        self.service, self.sid, self.channel, self.live = service, sid, channel, live
        self.dialect = dialect
        self.turn = 0
        self.epoch = 0
        self.speaking = self.playing = self.closed = self.standby = False
        self.muted_generation = False
        self.last_voiced: float | None = None
        self.queued_until = 0.0
        self.awaiting_audio = False
        self.silent_samples = 0
        self.leading: deque[bytes] = deque(maxlen=3)
        self.caller = ""
        self.checked_input = asyncio.Event()
        self.text: list[str] = []
        self.buffer = bytearray()
        self.overflow = False
        self.attempted = False
        self.confirmations: dict[str, str] = {}
        self.spoken: set[str] = set()
        self.canceled: set[str] = set()
        self.active_calls: dict[str, int] = {}
        self.results: dict[str, tuple[str, Doc]] = {}
        self.jobs: set[asyncio.Task[None]] = set()
        self.provider_jobs: set[asyncio.Task[None]] = set()
        self.failure: Exception | None = None
        self.crashed = asyncio.Event()
        self.play_lock = asyncio.Lock()
        self.policy_lock = asyncio.Lock()
        self.operation_lock = asyncio.Lock()
        self.revision = -1
        self.standby_notice: tuple[str, str] | None = None
        self.wait_reply_turn = -1
        self.interrupted_turn = -1

    def schedule(self, coroutine: Any, *, provider: bool = False) -> None:
        task = asyncio.create_task(coroutine)
        self.jobs.add(task)
        if provider:
            self.provider_jobs.add(task)
        def finished(done: asyncio.Task[None]) -> None:
            self.jobs.discard(done)
            self.provider_jobs.discard(done)
            if not done.cancelled() and (error := done.exception()) is not None and not self.closed:
                self.failure = error if isinstance(error, Exception) else RuntimeError("Voice processing stopped.")
                self.crashed.set()
        task.add_done_callback(finished)

    def discard_audio(self) -> None:
        self.buffer.clear()
        self.text.clear()
        self.overflow = False

    async def clear(self, *, record: bool = True) -> None:
        self.epoch += 1
        self.discard_audio()
        self.queued_until = 0.0
        self.playing = False
        await self.channel.control("clear")
        if record and not self.standby and self.interrupted_turn != self.turn:
            self.interrupted_turn = self.turn
            with contextlib.suppress(DeskError):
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
            prior_turn = self.turn
            self.speaking = True
            self.canceled.update(k for k, t in self.active_calls.items() if t == prior_turn)
            if self.queued_until > time.monotonic() or self.buffer:
                self.muted_generation = bool(self.buffer)
                await self.clear()
            self.epoch += 1
            self.discard_audio()
            self.turn += 1
            self.checked_input.set()  # Wake jobs from the obsolete caller turn.
            self.checked_input = asyncio.Event()
            self.caller = ""
            self.confirmations.clear()
            self.attempted = False
            self.awaiting_audio = False
            await self.live.send_realtime_input(activity_start=types.ActivityStart())
            data = b"".join(self.leading) + data
            self.leading.clear()
        await self.live.send_realtime_input(audio=types.Blob(data=data, mime_type="audio/pcm;rate=16000"))
        if self.silent_samples >= 3600:
            await self.end_input()

    async def read_caller(self) -> None:
        while True:
            kind, data = await self.channel.next_input()
            if kind == "audio":
                await self.audio_in(data)
            elif kind == "end_input":
                await self.end_input()
            elif kind == "interrupt":
                self.muted_generation = bool(self.buffer)
                self.canceled.update(self.active_calls)
                await self.clear()
            elif kind == "ping":
                await self.channel.control("pong")

    async def deliver(self, text: str, epoch: int, *, native: bytes = b"", waiting: bool = False) -> bool:
        """This is the sole path to the speaker; the caller supplies approved text."""
        if not text or self.closed or epoch != self.epoch:
            return False
        pcm = native or await asyncio.to_thread(_trusted_pcm, text)
        async with self.play_lock:
            if self.closed or epoch != self.epoch or (self.speaking and not waiting):
                return False
            state = await self.service.get(self.sid)
            if state["status"] != ("escalated" if waiting else "active") or epoch != self.epoch:
                return False
            if not waiting:
                # Records only words that actually passed the audible-response gate.
                try:
                    await self.service.agent_text(self.sid, text)
                except DeskError:
                    return False
            if self.closed or epoch != self.epoch:
                return False
            await self.channel.control("audio_start", source="gemini-native" if native else "verified-tts", text=text, bytes=len(pcm))
            self.queued_until = max(time.monotonic(), self.queued_until) + len(pcm) / 48000
            self.playing = True
            first = time.monotonic()
            for offset in range(0, len(pcm), 9600):
                if self.closed or epoch != self.epoch:
                    return False
                await self.channel.output(pcm[offset:offset + 9600])
            if self.awaiting_audio and self.last_voiced is not None and not waiting:
                self.awaiting_audio = False
                ms = max(0, round((first - self.last_voiced) * 1000))
                await self.channel.control("latency", ms=ms)
                with contextlib.suppress(DeskError):
                    await self.service.latency(self.sid, ms)
            return True

    async def policy_state(self, snapshot: Doc) -> None:
        async with self.policy_lock:
            await self.apply_policy(snapshot)

    async def apply_policy(self, snapshot: Doc) -> None:
        revision = snapshot.get("revision", 0)
        if revision < self.revision:
            return
        self.revision = revision
        status = snapshot["status"]
        if status in {"supervisor", "completed", "resolved"}:
            self.closed = True
            await self.clear(record=False)
            await self.channel.control("taken_over" if status == "supervisor" else "ended",
                                       message="Supervisor has control." if status == "supervisor" else "Call ended.")
            raise CallEnded
        if status != "escalated":
            return
        escalation = snapshot.get("escalation") or {}
        reference = str(escalation.get("reference") or "")
        # Only the service's own dispatch readback may name a delivered destination.
        confirmation = str(escalation.get("confirmation") or (f"Escalation {reference} is recorded. " + WAITING if reference else WAITING))
        key = (reference, confirmation)
        first = not self.standby
        self.standby = True
        self.checked_input.set()
        self.canceled.update(k for k in self.active_calls if k not in self.results)
        if key == self.standby_notice:
            return
        self.standby_notice = key
        if first or self.queued_until > time.monotonic():
            await self.clear(record=False)
        await self.channel.control("handoff", message=confirmation, reference=reference, standby=True)
        # An earlier dispatch update may have started synthesizing a different status.
        self.epoch += 1
        self.wait_reply_turn = self.turn
        self.schedule(self.deliver(confirmation, self.epoch, waiting=True))

    async def watch_policy(self) -> None:
        async for state in self.service.listen(self.sid):
            await self.policy_state(state)

    async def transcript(self, value: types.Transcription | None, interim: bool = False) -> None:
        if not value:
            return
        if interim or value.finished is False:
            self.checked_input.clear()
        if value.text:
            if interim:
                text = value.text
            else:
                self.caller += value.text
                text = self.caller
            if len(text) > 2400:
                raise ValueError("Spoken turn exceeds the policy evaluation limit")
            snapshot = await self.service.input_text(self.sid, text, turn_id=f"voice-{self.turn}", wait_dispatch=False)
            await self.policy_state(snapshot)
        if not interim and self.caller and (value.finished is True or (value.finished is None and not self.speaking)):
            self.checked_input.set()
            if self.standby and self.wait_reply_turn != self.turn:
                self.wait_reply_turn = self.turn
                self.schedule(self.deliver(WAITING, self.epoch, waiting=True))

    def cancel_calls(self, ids: list[str]) -> None:
        self.canceled.update(ids)
        for call_id in ids:
            self.confirmations.pop(call_id, None)

    async def tool_event(self, kind: str, call_id: str, name: str, result: Doc | None = None) -> None:
        result = result or {}
        status = str(result.get("status", "running" if kind == "tool_started" else "error"))
        if status not in {"running", "success", "partial", "error", "review_needed"}:
            status = "error"
        raw_id = str(result.get("externalId") or "")
        external_id = raw_id if re.fullmatch(r"[A-Za-z0-9._-]{1,240}", raw_id) else None
        proof = str(result.get("proofUrl") or "")
        parsed = urlsplit(proof)
        permitted = {"docs.google.com", "calendar.google.com", "drive.google.com", "console.cloud.google.com", "mail.google.com"}
        safe_url = proof if (parsed.scheme == "https" and parsed.hostname in permitted and not parsed.username
                             and not re.search(r"token=|signature=|credential=", proof, re.I)) else None
        timestamp = datetime.now(UTC).isoformat(timespec="milliseconds")
        # Cloud logs need correlation without arguments, transcripts, proof URLs or mailbox identities.
        print(json.dumps({"severity": "INFO", "event": kind, "tool": name, "status": status,
                          "correlation": hashlib.sha256((self.sid + "/" + call_id).encode()).hexdigest()[:20],
                          "hasExternalId": bool(external_id), "hasProof": bool(safe_url), "timestamp": timestamp}), flush=True)
        if not self.closed:
            with contextlib.suppress(RuntimeError, WebSocketDisconnect, OSError):
                await self.channel.control(kind, callId=call_id, name=name, status=status, externalId=external_id,
                                           proofUrl=safe_url, timestamp=timestamp)

    async def run_call(self, call: types.FunctionCall, turn: int, checked: asyncio.Event) -> types.FunctionResponse | None:
        # Preserve IDs all the way through execution and the Gemini response. ID-less
        # observations and writes on older models get a stable local reservation key.
        # Never invent a provider response ID when an older model omitted that field.
        name = call.name or ""
        args = dict(call.args or {})
        signature = json.dumps([name, args], sort_keys=True, ensure_ascii=False)
        call_id = call.id or f"voice-{turn}-{hashlib.sha256(signature.encode()).hexdigest()[:20]}"
        if call_id in self.canceled:
            return None
        if self.standby and name != "escalate_to_supervisor":
            result: Doc = {"success": False, "error": "Supervisor standby. No business actions are allowed."}
        elif name not in TOOLS:
            result = {"success": False, "error": "Unknown tool."}
        elif call.will_continue or call.partial_args:
            # Never execute incremental JSON fragments.
            return None if call.will_continue else types.FunctionResponse(id=call.id, name=name, response={
                "success": False, "error": "Complete structured arguments are required."})
        else:
            if turn > 0 and not checked.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(checked.wait(), 1.5)
            async with self.operation_lock:
                cached = self.results.get(call_id)
                if self.closed or turn != self.turn or call_id in self.canceled:
                    return None
                if cached:
                    result = cached[1] if cached[0] == signature else {
                        "success": False, "error": "Function call ID was reused with different parameters."}
                elif not turn or self.speaking or not checked.is_set() or not self.caller.strip():
                    result = {"success": False, "error": "Wait for the completed, policy-checked caller transcript."}
                else:
                    await self.tool_event("tool_started", call_id, name)
                    try:
                        result = await self.service.invoke(self.sid, name, args, call_id=call_id)
                    except Exception:
                        result = {"success": False, "status": "error", "error": FAILURE}
                    await self.tool_event("tool_completed", call_id, name, result)
                    self.results[call_id] = (signature, result)
        if self.closed or call_id in self.canceled or turn != self.turn:
            return None  # An already started provider write still completed its durable audit above.
        snapshot = await self.service.get(self.sid)
        await self.policy_state(snapshot)
        verified = result.get("success") is True and result.get("status") == "success"
        partial_visit = name == "book_service_visit" and result.get("status") == "partial" and result.get("bookingVerified") is True
        if (verified or partial_visit) and result.get("confirmation"):
            phrase = str(result["confirmation"])
        else:
            phrase = FAILURE
        if not self.standby:
            self.confirmations[call_id] = phrase
        # No transcript or provider-supplied content can become a receipt approval.
        return types.FunctionResponse(id=call.id, name=name, response=result)

    async def tool_calls(self, calls: list[types.FunctionCall], turn: int | None = None,
                         checked: asyncio.Event | None = None) -> None:
        turn = self.turn if turn is None else turn
        checked = self.checked_input if checked is None else checked
        responses: list[types.FunctionResponse] = []
        try:
            for call in calls:
                response = await self.run_call(call, turn, checked)
                if response is not None:
                    responses.append(response)
            if responses and not self.closed:
                await self.live.send_tool_response(function_responses=responses)
                if not self.standby and self.confirmations:
                    self.schedule(self.fallback_after_model(turn, self.epoch))
        finally:
            for call in calls:
                if call.id and self.active_calls.get(call.id) == turn:
                    self.active_calls.pop(call.id)

    async def fallback_after_model(self, turn: int, epoch: int) -> None:
        # Give native Gemini one opportunity to read back the exact receipt. A missing
        # or unfaithful readback should never leave a successful caller waiting.
        await asyncio.sleep(2.2)
        if self.turn == turn and epoch == self.epoch and not self.standby:
            await self.respond("", b"", epoch, receipt_only=True)

    async def respond(self, transcript: str, pcm: bytes, epoch: int, *, receipt_only: bool = False) -> None:
        if self.closed or self.standby or epoch != self.epoch or self.speaking:
            return
        approved = [(k, v) for k, v in self.confirmations.items() if k not in self.spoken and k not in self.canceled]
        if approved:
            phrase = " ".join(dict.fromkeys(v for _, v in approved))
            self.spoken.update(k for k, _ in approved)
            exact = " ".join(transcript.split()).casefold().rstrip(".?!।") == " ".join(phrase.split()).casefold().rstrip(".?!।")
            await self.deliver(phrase, epoch, native=pcm if exact else b"")
        elif receipt_only or self.active_calls or self.attempted:
            return
        elif pcm and _words(transcript) in SAFE_NATIVE:
            await self.deliver(transcript, epoch, native=pcm)
        else:
            # Model speech is neither the authority for tool completion nor suitable
            # for semantic guesswork across scripts. Offer a contextual, bounded turn.
            if re.search(r"book|dispatch|technician|reset|ticket|send|email|visit|refund", self.caller, re.I):
                phrase = FAILURE
            elif re.search(r"\b(hello|hi|hey|namaste|vanakkam)\b", self.caller, re.I):
                phrase = OPENINGS.get(self.dialect, OPENINGS["ENGLISH"])
            elif re.search(r"\b(ac|fridge|refrigerator|washer)\b", self.caller, re.I):
                phrase = QUESTIONS[1]
            else:
                phrase = OPENINGS.get(self.dialect, QUESTIONS[0])
            await self.deliver(phrase, epoch)

    async def handle(self, msg: types.LiveServerMessage) -> None:
        if msg.go_away:
            await self.channel.control("notice", message="The voice provider is nearing its connection limit. Your call record is saved.")
        if msg.tool_call_cancellation:
            self.cancel_calls(msg.tool_call_cancellation.ids or [])
        content = msg.server_content
        if content:
            await self.transcript(getattr(content, "interim_input_transcription", None), interim=True)
            await self.transcript(content.input_transcription)
            if content.interrupted:
                if self.buffer or self.queued_until > time.monotonic():
                    await self.clear()
                self.muted_generation = False
                self.discard_audio()
            output_allowed = not (self.closed or self.standby or self.speaking or content.interrupted or self.muted_generation)
            if output_allowed and not self.overflow:
                if content.output_transcription and content.output_transcription.text:
                    self.text.append(content.output_transcription.text)
                for part in (content.model_turn.parts or []) if content.model_turn else []:
                    blob = part.inline_data
                    if blob and blob.data and (blob.mime_type or "").startswith("audio/pcm"):
                        self.buffer.extend(blob.data)
                if len(self.buffer) > 1440000 or sum(map(len, self.text)) > 3200:
                    self.discard_audio()
                    self.overflow = True
            if content.generation_complete or content.turn_complete:
                if output_allowed and (self.buffer or self.text or self.overflow):
                    text, pcm = "".join(self.text), bytes(self.buffer)
                    # Prevent a later fragment from claiming words that arrived in an earlier generation.
                    self.schedule(self.respond(text, pcm, self.epoch))
                self.discard_audio()
                self.muted_generation = False
        if msg.tool_call and msg.tool_call.function_calls:
            calls = msg.tool_call.function_calls
            self.attempted = True
            for call in calls:
                if call.id:
                    self.active_calls[call.id] = self.turn
            self.schedule(self.tool_calls(calls, self.turn, self.checked_input), provider=True)

    async def read_model(self) -> None:
        while True:
            received = False
            async for msg in self.live.receive():
                received = True
                await self.handle(msg)
            if not received:
                await self.channel.control("error", message="The voice provider closed the stream. Reconnect from the voice panel. Your call record is saved.")
                raise CallEnded

    async def run(self) -> None:
        tasks = [asyncio.create_task(coro) for coro in (self.read_caller(), self.read_model(), self.watch_policy(),
                                                        self.crashed.wait())]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if self.failure is not None:
                raise self.failure
            for task in done:
                task.result()
        finally:
            self.closed = True
            self.checked_input.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # Disconnected calls must stop metering promptly. Already submitted tool
            # writes retain their service task until the transaction records its result.
            with contextlib.suppress(Exception):
                await self.live.close()
            for job in self.jobs - self.provider_jobs:
                job.cancel()
            if self.jobs:
                await asyncio.gather(*list(self.jobs), return_exceptions=True)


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
    if snapshot["mode"] != "live" or snapshot["status"] not in {"ready", "active"}:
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
                await Bridge(service, sid, channel, live, snapshot["dialect"]).run()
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
                if snapshot["status"] != "supervisor":
                    raise HTTPException(409, "Supervisor takeover is required.")
                recent = next((row["text"] for row in reversed(snapshot["transcript"])
                               if row["speaker"] == "caller"), "")
                ET.SubElement(root, "Say").text = (
                    f"Vylkor Desk handoff. {snapshot['summary'][:450]}. "
                    f"The caller last said: {recent[:180]}. "
                    f"{len(snapshot['actions'])} tool actions are recorded. Connecting you now."
                )
                return _xml(root)
            if snapshot["status"] == "supervisor":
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
