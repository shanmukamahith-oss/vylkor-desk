#!/usr/bin/env python3
"""Run one short native Gemini voice probe. No provider retries or live connector calls."""
from __future__ import annotations

import argparse
import asyncio
import audioop
import json
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

ROOT = Path(__file__).resolve().parents[1]
KEY_FILE = ROOT / ".local" / "operator-key"
FRAME_SIZE = 640  # 20 ms mono PCM16 at 16 kHz.


class ProbeError(Exception):
    pass


class DirectConnection(connect):
    def process_redirect(self, exc: Exception) -> Exception | str:
        # The capability belongs exclusively to the specified service.
        return exc


def origin(value: str) -> str:
    u = urlsplit(value)
    local = u.hostname in {"localhost", "127.0.0.1", "::1"}
    if ((not local and (u.scheme != "https" or not (u.hostname or "").endswith(".run.app")))
            or u.scheme not in {"https", "http"} or u.username or u.password
            or u.path not in {"", "/"} or u.query or u.fragment):
        raise ProbeError("Use an explicit HTTPS Cloud Run origin or a loopback fixture URL.")
    return value.rstrip("/")


def pcm_input(source: Path | None) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        if source is None:
            if not shutil.which("say") or not shutil.which("afconvert"):
                raise ProbeError("Pass --wav with a short spoken greeting on this platform.")
            raw, source = Path(tmp) / "speech.aiff", Path(tmp) / "speech.wav"
            subprocess.run(["say", "-o", str(raw), "Please say hello to Vylkor Desk."],
                           check=True, capture_output=True, timeout=12)
            subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(raw), str(source)],
                           check=True, capture_output=True, timeout=8)
        with wave.open(str(source), "rb") as reader:
            width, channels, rate = reader.getsampwidth(), reader.getnchannels(), reader.getframerate()
            if (width not in {1, 2, 3, 4} or channels not in {1, 2} or not 8000 <= rate <= 96000
                    or not 0 < reader.getnframes() <= rate * 7 or reader.getcomptype() != "NONE"):
                raise ProbeError("Use up to seven seconds of mono or stereo uncompressed PCM speech.")
            raw_bytes = reader.readframes(reader.getnframes())
    if width == 1:
        raw_bytes = audioop.bias(raw_bytes, 1, -128)
    pcm = audioop.lin2lin(raw_bytes, width, 2)
    if channels == 2:
        pcm = audioop.tomono(pcm, 2, 0.5, 0.5)
    if rate != 16000:
        pcm, _ = audioop.ratecv(pcm, 2, 1, rate, 16000, None)
    frames = [pcm[i:i + FRAME_SIZE] for i in range(0, len(pcm), FRAME_SIZE)]
    voiced = [i for i, frame in enumerate(frames) if audioop.rms(frame, 2) >= 550]
    if len(voiced) < 5:
        raise ProbeError("Greeting has insufficient audible speech.")
    return b"".join(frames[max(0, voiced[0] - 2):voiced[-1] + 2])


def sanitized(message: str) -> str:
    # Never copy provider diagnostics, URLs, key material or transcript text into output.
    s = message.casefold()
    for needle, label in (
        ("access denied", "session access denied"), ("already active", "session already claimed"),
        ("new live", "session was not ready for live audio"), ("unconfigured", "Gemini credentials unavailable"),
        ("operator key", "operator key rejected"), ("handshake", "session handshake rejected"),
        ("time limit", "backend call duration limit reached"), ("supervisor", "policy handoff triggered"),
        ("permission_denied", "provider permission denied"), ("resource_exhausted", "provider quota exhausted"),
        ("invalid_argument", "provider setup was rejected"), ("not_found", "provider model unavailable"),
        ("live voice stopped", "server closed Gemini stream; provider cause unavailable in client response"),
    ):
        if needle in s:
            return label
    return "unrecognized response from the voice service"


async def verify(url: str, key: str, pcm: bytes) -> dict[str, Any]:
    metrics: dict[str, Any] = {"attempts": 0, "inputAudioMs": round(len(pcm) / 32),
                               "nativeOutputBytes": 0, "nativeNonSilent": False,
                               "serverFirstAudioMs": None}
    ws_url = ("wss" if url.startswith("https:") else "ws") + url[url.index(":"):] + "/ws/voice"
    stage = "health"
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as http:
            health = await http.get(url + "/api/health")
            if health.status_code != 200:
                raise ProbeError(f"Health returned HTTP {health.status_code}.")
            if health.json().get("connectors") != "sandbox" or health.json().get("voice") != "configured":
                raise ProbeError("Requires configured Gemini voice and sandbox connectors.")
            stage = "create session"
            create = await http.post(url + "/api/sessions", headers={"X-Live-Key": key},
                                     json={"dialect": "ENGLISH", "live": True})
            if create.status_code != 201:
                raise ProbeError(f"Session creation returned HTTP {create.status_code}.")
            session = create.json()
            if session["mode"] != "live" or session["status"] != "ready":
                raise ProbeError("Server did not issue a ready live session.")
            stage = "open voice stream"
            async with asyncio.timeout(35):
                # One connection only. Reconnection iteration is deliberately unused.
                async with DirectConnection(ws_url, open_timeout=8, close_timeout=2, max_size=1048576) as ws:
                    metrics["attempts"] = 1
                    await ws.send(json.dumps({"type": "auth", "sessionId": session["id"], "token": session["accessToken"]}))
                    try:
                        first = json.loads(await asyncio.wait_for(ws.recv(), timeout=12))
                        if first.get("type") != "ready":
                            raise ProbeError(sanitized(first.get("message", "")))
                        stage = "send greeting"
                        for i in range(0, len(pcm), FRAME_SIZE):
                            await ws.send(pcm[i:i + FRAME_SIZE])
                            await asyncio.sleep(0.02)
                        await ws.send(json.dumps({"type": "end_input"}))
                        stage = "receive native audio"
                        while True:
                            try:
                                item = await asyncio.wait_for(ws.recv(), timeout=1.0 if metrics["nativeOutputBytes"] else 9)
                            except TimeoutError:
                                if metrics["nativeOutputBytes"]:
                                    break
                                raise
                            if isinstance(item, bytes):
                                if not item or len(item) % 2:
                                    raise ProbeError("Invalid native PCM16 response frame.")
                                metrics["nativeOutputBytes"] += len(item)
                                metrics["nativeNonSilent"] |= audioop.rms(item, 2) >= 20
                            else:
                                event = json.loads(item)
                                if event.get("type") in {"error", "handoff"}:
                                    raise ProbeError(sanitized(event.get("message", "")))
                                if event.get("type") == "latency" and isinstance(event.get("ms"), int):
                                    metrics["serverFirstAudioMs"] = event["ms"]
                            if (metrics["nativeOutputBytes"] >= 24000 and metrics["nativeNonSilent"]
                                    and metrics["serverFirstAudioMs"] is not None):
                                break
                    finally:
                        try:
                            await ws.send('{"type":"stop"}')
                            await asyncio.wait_for(ws.wait_closed(), timeout=2)
                        except (TimeoutError, ConnectionClosed):
                            pass
            stage = "session readback"
            read = await http.get(url + "/api/sessions/" + session["id"], headers={"X-Session-Token": session["accessToken"]})
            if read.status_code != 200:
                raise ProbeError(f"Session readback returned HTTP {read.status_code}.")
            snapshot = read.json()
            metrics["sessionStatus"] = snapshot.get("status")
            metrics["transcriptRows"] = len(snapshot.get("transcript", []))
            metrics["toolActions"] = len(snapshot.get("actions", []))
            if any(a.get("mode") != "sandbox" for a in snapshot.get("actions", [])):
                raise ProbeError("Session reported a connector outside sandbox mode.")
            if not metrics["nativeOutputBytes"] or not metrics["nativeNonSilent"]:
                raise ProbeError("No audible native PCM16 response.")
        return {"ok": True, **metrics}
    except ProbeError as exc:
        detail = str(exc)
    except TimeoutError:
        detail = "Time limit reached."
    except ConnectionClosed as exc:
        detail = f"WebSocket closed (code {exc.rcvd.code if exc.rcvd else 1006})."
    except InvalidStatus as exc:
        detail = f"WebSocket upgrade returned HTTP {exc.response.status_code}."
    except Exception as exc:
        detail = "Unexpected " + type(exc).__name__ + "."
    return {"ok": False, "stage": stage, "error": detail, **metrics}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="Exact deployed Cloud Run service origin")
    parser.add_argument("--wav", type=Path, help="Short synthetic spoken greeting; defaults to local macOS speech synthesis")
    args = parser.parse_args()
    try:
        url = origin(args.url)
        greeting = pcm_input(args.wav)
        if not KEY_FILE.is_file():
            raise ProbeError("Local operator key file is missing.")
        key = KEY_FILE.read_text().strip()
        if not key or len(key) > 4096:
            raise ProbeError("Local operator key file is empty or malformed.")
        result = asyncio.run(verify(url, key, greeting))
    except ProbeError as exc:
        result = {"ok": False, "attempts": 0, "error": str(exc)}
    except Exception as exc:
        result = {"ok": False, "attempts": 0, "error": "Local preparation failed (" + type(exc).__name__ + ")."}
    print(json.dumps(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
