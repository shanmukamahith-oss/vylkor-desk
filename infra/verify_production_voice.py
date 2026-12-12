#!/usr/bin/env python3
"""Exercise the real deployed caller path with a customer's signed-in browser state and recorded WAVs.

Each --wav is a separate audible caller turn. For booking tests, provide real consent
only for an intended booking. Store the browser's Playwright storage state privately.
The command writes a private verification record under .local, and never exports cookies.
"""
from __future__ import annotations

import argparse
import asyncio
import audioop
import contextlib
import json
import os
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed


class CustomerSocket(connect):
    def process_redirect(self, exc: Exception) -> Exception | str:
        # The session cookie belongs exclusively to the exact confirmed origin.
        return exc


def pcm16(source: Path) -> bytes:
    with wave.open(str(source), "rb") as reader:
        width, channels, rate = reader.getsampwidth(), reader.getnchannels(), reader.getframerate()
        if (width not in {2, 3, 4} or channels not in {1, 2} or not 8000 <= rate <= 96000
                or not 0 < reader.getnframes() <= rate * 30 or reader.getcomptype() != "NONE"):
            raise ValueError("Provide up to 30 seconds of uncompressed mono or stereo PCM per caller turn.")
        data = reader.readframes(reader.getnframes())
    if channels == 2:
        data = audioop.tomono(data, width, 0.5, 0.5)
    if width != 2:
        data = audioop.lin2lin(data, width, 2)
    if rate != 16000:
        data, _ = audioop.ratecv(data, 2, 1, rate, 16000, None)
    return data


def customer_cookie(state: Path, base: str) -> str:
    parts = urlsplit(base)
    local = parts.hostname in {"127.0.0.1", "localhost"}
    if ((parts.scheme != "https" and not (local and parts.scheme == "http"))
            or parts.path not in {"", "/"} or parts.query or parts.fragment or parts.username or parts.password):
        raise ValueError("Supply the exact HTTPS customer-service origin or local test origin.")
    if state.stat().st_mode & 0o077:
        raise ValueError("Protect the signed-in storage state with chmod 600.")
    for cookie in json.loads(state.read_text()).get("cookies", []):
        if (cookie.get("name") == "__Host-vylkor-session" and cookie.get("domain") == parts.hostname
                and cookie.get("path") == "/" and cookie.get("secure") and cookie.get("httpOnly")
                and (cookie.get("expires", -1) == -1 or cookie["expires"] > time.time())):
            return str(cookie["value"])
    raise ValueError("No current signed-in customer session matches the selected origin.")


async def probe(args: argparse.Namespace) -> dict:
    base = args.origin.rstrip("/")
    value = customer_cookie(args.storage_state, base)
    frames = [pcm16(p) for p in args.wav]
    folder = Path(__file__).resolve().parents[1] / ".local" / "voice-verification"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="customer-", dir=folder))
    report: dict = {"ok": False, "audio": [], "controls": [], "actions": [], "callerTurns": len(frames)}
    began = time.monotonic()
    def elapsed() -> int:
        return round((time.monotonic() - began) * 1000)
    try:
        async with httpx.AsyncClient(base_url=base, timeout=20, follow_redirects=False,
                                     headers={"Origin": base, "Cookie": "__Host-vylkor-session=" + value}) as client:
            account = (await client.get("/api/me")).raise_for_status().json()
            if not account.get("user") or not account.get("profile"):
                raise ValueError("Sign in with Google and finish the service profile first.")
            uid = account["user"]["uid"]
            meta = (await client.post("/api/sessions", json={"dialect": args.dialect},
                                      headers={"X-CSRF-Token": account["csrfToken"]})).raise_for_status().json()
            report["sessionId"] = sid = meta["id"]
            print(json.dumps({"sessionId":sid,"privateReport":str(out/"report.json")}), flush=True)
            if meta.get("customerUid") != uid:
                raise ValueError("This session does not belong to the signed-in user.")
            creds = {"X-Session-Token": meta["accessToken"]}
            async def snapshot():
                snap = (await client.get("/api/sessions/"+sid,headers=creds)).raise_for_status().json()
                report["actions"] = [{"tool":a["tool"],"success":a.get("success"),"id":a.get("id"),
                                       "externalId":(a.get("payload",{}).get("result") or {}).get("externalId")}
                                      for a in snap["actions"]]
                return snap
            wsurl = ("wss" if base.startswith("https:") else "ws") + base[base.index(":"):] + "/ws/voice"
            async with CustomerSocket(wsurl, origin=base, additional_headers={"Cookie": "__Host-vylkor-session=" + value},
                                      open_timeout=15, close_timeout=2, max_size=1000000) as ws:
                await ws.send(json.dumps({"type":"auth","token":meta["accessToken"],"sessionId":sid,"audioHandshake":1}))
                setup = json.loads(await asyncio.wait_for(ws.recv(), 20))
                if setup.get("type") != "setup_complete":
                    raise ValueError("Gemini did not acknowledge setup.")
                await ws.send(json.dumps({"type":"audio_ready"}))
                ready = json.loads(await asyncio.wait_for(ws.recv(), 10))
                if ready.get("type") != "ready" or ready.get("voice") != "Kore":
                    raise ValueError("The configured native voice did not acknowledge setup.")
                report["readyMs"] = elapsed()
                buffers: list[bytearray] = []
                async def receive():
                    async for event in ws:
                        if isinstance(event, bytes):
                            if not buffers or len(event) % 2:
                                raise ValueError("Unexpected audio packet.")
                            buffers[-1].extend(event)
                            continue
                        msg = json.loads(event)
                        if msg["type"] == "audio_start":
                            if msg.get("source") != "gemini-native" or msg.get("voice") != "Kore":
                                raise ValueError("Unexpected playback source or voice.")
                            buffers.append(bytearray())
                            report["audio"].append({**msg, "arrivalMs":elapsed()})
                        elif msg["type"] == "audio_end" and report["audio"]:
                            report["audio"][-1].update(endedMs=elapsed(), bytes=len(buffers[-1]))
                        elif msg["type"] == "clear" and report["audio"]:
                            report["audio"][-1].update(interrupted=True, interruptMs=elapsed())
                        elif msg["type"] == "error":
                            raise ValueError("The live voice provider reported a failure.")
                        else:
                            if msg["type"]=="tool_completed":
                                print(json.dumps({k:msg.get(k) for k in ("type","name","status","externalId")}),flush=True)
                            report["controls"].append({k:v for k,v in msg.items() if k in
                                {"type","ms","kind","turn","name","status","externalId","reference","callId"}} | {"arrivalMs":elapsed()})
                task = asyncio.create_task(receive())
                async def speech_after(count: int, *, complete: bool = True) -> None:
                    async with asyncio.timeout(45):
                        while True:
                            for index in range(count, len(buffers)):
                                if buffers[index] and (not complete or "endedMs" in report["audio"][index]):
                                    return
                            if task.done():
                                await task
                                raise ValueError("Voice stream closed before a reply.")
                            await asyncio.sleep(.02)

                try:
                    await speech_after(0, complete=not args.interrupt_menu)
                    for i, pcm in enumerate(frames):
                        count = len(buffers)
                        # Send microphone data in real time. Only native server VAD can
                        # interrupt the model or mark end of speech, just as in the portal.
                        if i == 0 and args.interrupt_menu:
                            await asyncio.sleep(.2)
                        start = time.monotonic()
                        last_voice_ms = None
                        for offset in range(0, len(pcm), 640):
                            block = pcm[offset:offset+640]
                            await ws.send(block)
                            if audioop.rms(block, 2) > 100:
                                last_voice_ms = elapsed()
                            await asyncio.sleep(max(0, start+(offset+len(block))/32000-time.monotonic()))
                        for _ in range(55):
                            await ws.send(bytes(640))
                            await asyncio.sleep(.02)
                        await speech_after(count)
                        if last_voice_ms is not None:
                            report["audio"][count]["lastVoicedInputToFirstOutputMs"] = report["audio"][count]["arrivalMs"] - last_voice_ms
                        await asyncio.sleep(.15)
                finally:
                    with contextlib.suppress(Exception):
                        await ws.send('{"type":"stop"}')
                        await asyncio.wait_for(ws.wait_closed(), 3)
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    with contextlib.suppress(httpx.HTTPError):
                        await snapshot()
                    for i, buf in enumerate(buffers):
                        report["audio"][i].update(receivedBytes=len(buf), nonSilent=bool(buf and audioop.max(bytes(buf), 2)>100))
                        with wave.open(str(out / f"agent-{i+1}.wav"), "wb") as recording:
                            recording.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                            recording.writeframes(buf)
            record = await snapshot()
            report["interruptions"] = record["interruptions"]
            report["sessionStatus"] = record.get("status")
            if args.expect_tool and not any(a["tool"]==args.expect_tool and a["success"] and a["externalId"] for a in report["actions"]):
                raise ValueError("The expected verified external tool receipt is missing.")
            calls = {(e.get("name"), e.get("callId")) for e in report["controls"] if e["type"] == "gemini_function_call"}
            returned = [e for e in report["controls"] if e["type"] == "gemini_function_response"
                        and (e.get("name"), e.get("callId")) in calls]
            report["matchedGeminiFunctionResponses"] = [{"name":e["name"],"callId":e.get("callId"),"status":e.get("status")} for e in returned]
            if args.require_native_function and not any(e.get("name") == args.expect_tool and e.get("status") == "success" for e in returned):
                raise ValueError("Missing a matching Gemini function call and successful function response.")
            if args.interrupt_menu and not report["interruptions"]:
                raise ValueError("No interruption was recorded.")
            report["ok"] = bool(report["audio"]) and all(a["nonSilent"] and (a["receivedBytes"]==a.get("bytes") or a.get("interrupted")) for a in report["audio"])
    except Exception as exc:
        report["failure"] = type(exc).__name__
        if isinstance(exc, ConnectionClosed):
            report["transportClose"] = {"receivedCode": exc.rcvd.code if exc.rcvd else None,
                                        "sentCode": exc.sent.code if exc.sent else None}
        if type(exc) is ValueError:
            report["detail"] = str(exc)[:160]
    finally:
        (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n")
    return {"ok":report["ok"],"report":str(out/"report.json")}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    parser.add_argument("--storage-state",required=True,type=Path,help="Private Playwright state from a Google-signed-in customer at this origin.")
    parser.add_argument("--wav",type=Path,action="append",default=[],help="Recorded caller speech, one WAV per turn.")
    parser.add_argument("--dialect",default="ENGLISH",choices=["AUTO","ENGLISH","HINDI","HINGLISH","TAMIL","TANGLISH","TELUGU","KANNADA","MALAYALAM"])
    parser.add_argument("--expect-tool",help="Require a matching successful provider receipt for this call.")
    parser.add_argument("--interrupt-opening","--interrupt-menu",dest="interrupt_menu",action="store_true")
    parser.add_argument("--require-native-function",action="store_true",help="Require the actual Gemini function call and successfully returned matching response for --expect-tool.")

    args=parser.parse_args()
    if args.require_native_function and not args.expect_tool:
        parser.error("--require-native-function requires --expect-tool.")
    if args.interrupt_menu and not args.wav:
        parser.error("--interrupt-opening requires caller speech")
    os.umask(0o077)
    result=asyncio.run(probe(args))
    print(json.dumps(result))
    raise SystemExit(0 if result["ok"] else 1)
