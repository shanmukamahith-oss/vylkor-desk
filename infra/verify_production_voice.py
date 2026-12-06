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
import re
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
            route = "/api/sessions"
            if args.resume_escalation:
                route = "/api/me/escalations/" + args.resume_escalation + "/rejoin"
                report["resumedExistingEscalation"] = args.resume_escalation
            meta = (await client.post(route, json={} if args.resume_escalation else {"dialect": args.dialect},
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
                            report["audio"][-1].update(text=msg["text"], bytes=msg["bytes"])
                        elif msg["type"] == "error":
                            raise ValueError("The live voice provider reported a failure.")
                        else:
                            if msg["type"]=="tool_completed":
                                print(json.dumps({k:msg.get(k) for k in ("type","name","status","externalId")}),flush=True)
                            report["controls"].append({k:v for k,v in msg.items() if k in
                                {"type","ms","kind","turn","name","status","externalId","reference","callId"}} | {"arrivalMs":elapsed()})
                task = asyncio.create_task(receive())
                async def speech_after(i: int, timeout: float) -> None:
                    async with asyncio.timeout(timeout):
                        while not (len(buffers) > i and report["audio"][-1].get("bytes") and len(buffers[-1]) >= report["audio"][-1]["bytes"]):
                            if task.done():
                                await task
                                raise ValueError("Voice stream closed before a reply.")
                            await asyncio.sleep(.04)
                try:
                    await speech_after(0, 25)
                    if args.resume_escalation:
                        async with asyncio.timeout(32):
                            while not any("supervisor alert was sent" in a.get("text", "").casefold() for a in report["audio"]):
                                await asyncio.sleep(.1)
                        record = await snapshot()
                        if (record.get("escalation") or {}).get("reference") != args.resume_escalation:
                            raise ValueError("Rejoined a different escalation.")
                        report["escalationReference"] = args.resume_escalation
                        await asyncio.sleep(min(12,report["audio"][-1].get("bytes",0)/48000))
                    elif not re.search(r"welcome to .+desk[.!?].*appliance", report["audio"][0].get("text", ""), re.I):
                        raise ValueError("The full opening was not received.")
                    elif args.interrupt_menu and frames:
                        await asyncio.sleep(.45)
                        report["audio"][0]["interrupted"] = True
                    else:
                        await asyncio.sleep(report["audio"][0]["bytes"]/48000)
                    for i, pcm in enumerate(frames):
                        n = len(buffers)
                        if i == 0 and args.interrupt_menu:
                            await ws.send('{"type":"interrupt"}')
                        start = time.monotonic()
                        for offset in range(0, len(pcm), 640):
                            block = pcm[offset:offset+640]
                            await ws.send(block)
                            await asyncio.sleep(max(0, start+(offset+len(block))/32000-time.monotonic()))
                        await ws.send('{"type":"end_input"}')
                        await speech_after(n, 45)
                        if args.expect_tool == "book_service_visit" and i == len(frames)-2:
                            async with asyncio.timeout(35):
                                while not (any(e.get("name") == "prepare_service_visit" and e["type"]=="tool_completed"
                                               and e.get("status")=="success" for e in report["controls"]) and
                                           any("shall i book" in a.get("text","").casefold() for a in report["audio"][n:])):
                                    await asyncio.sleep(.1)
                            # Let the caller hear the terms before speaking consent.
                            await asyncio.sleep(min(13, report["audio"][-1].get("bytes",0)/48000))
                        if args.expect_tool == "book_service_visit" and i == len(frames)-1:
                            async with asyncio.timeout(40):
                                while not (any(e.get("type")=="tool_completed" and e.get("name")==args.expect_tool
                                               for e in report["controls"])
                                           and any("booked" in a.get("text","").casefold() for a in report["audio"][n:])):
                                    await asyncio.sleep(.1)
                        if args.expect_tool == "escalate_to_supervisor" and not args.resume_escalation and i==0:
                            async with asyncio.timeout(35):
                                while not any("supervisor alert was sent" in a.get("text","").casefold() for a in report["audio"][n:]):
                                    await asyncio.sleep(.1)
                            ref=(await snapshot()).get("escalation",{}).get("reference")
                            if not ref: raise ValueError("A verified routing reference is missing.")
                            report["escalationReference"]=ref
                            print(json.dumps({"escalationReference":ref}),flush=True)
                            # Give the caller the complete verified route announcement before its follow-up.
                            await asyncio.sleep(min(12, report["audio"][-1].get("bytes",0)/48000))
                        if (args.takeover or args.observe_takeover) and i==len(frames)-1:
                            ref=report["escalationReference"]
                            async with asyncio.timeout(30):
                                while not any("while we wait for the supervisor" in a.get("text", "").casefold()
                                              for a in report["audio"][n:]):
                                    await asyncio.sleep(.1)
                            if not buffers[-1] or audioop.max(bytes(buffers[-1]),2)<=100:
                                raise ValueError("The standby reply did not carry audible native PCM.")
                            print(json.dumps({"sameSocketStandbyObserved":True,"reference":ref}),flush=True)
                            if args.takeover:
                                handoff = (await client.post("/api/supervisor/escalations/"+ref+"/takeover",
                                          headers={"X-CSRF-Token":account["csrfToken"]})).raise_for_status().json()
                                if handoff["session"]["status"]!="supervisor": raise ValueError("Supervisor takeover failed.")
                            async with asyncio.timeout(120 if args.observe_takeover else 8):
                                while not any(e["type"]=="taken_over" for e in report["controls"]):
                                    await asyncio.sleep(.1)
                            report["sameSocketStandbyTakeover"]=True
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
    parser.add_argument("--dialect",default="ENGLISH",choices=["AUTO","ENGLISH","HINGLISH","TANGLISH"])
    parser.add_argument("--expect-tool",help="Require a matching successful provider receipt for this call.")
    parser.add_argument("--interrupt-opening","--interrupt-menu",dest="interrupt_menu",action="store_true")
    parser.add_argument("--resume-escalation",help="Rejoin an existing waiting case for this authenticated customer without requesting another supervisor alert.")
    parser.add_argument("--require-native-function",action="store_true",help="Require the actual Gemini function call and successfully returned matching response for --expect-tool.")
    take=parser.add_mutually_exclusive_group()
    take.add_argument("--takeover",action="store_true",help="Use the signed-in supervisor account to accept a verified warm handoff.")
    take.add_argument("--observe-takeover",action="store_true",help="Keep the connection open for a separate signed-in supervisor to accept in the UI.")

    args=parser.parse_args()
    if args.resume_escalation and not re.fullmatch(r"ESC-[0-9A-F]{12}",args.resume_escalation):
        parser.error("Use an existing escalation reference.")
    if args.require_native_function and not args.expect_tool:
        parser.error("--require-native-function requires --expect-tool.")
    if (args.takeover or args.observe_takeover) and (args.expect_tool!="escalate_to_supervisor" or len(args.wav)<(1 if args.resume_escalation else 2)):
        parser.error("Supervisor takeover requires a refund/hazard utterance and a follow-up WAV on the same call.")
    os.umask(0o077)
    result=asyncio.run(probe(args))
    print(json.dumps(result))
    raise SystemExit(0 if result["ok"] else 1)
