#!/usr/bin/env python3
"""Verify one deployed voice scenario with a single session and synthetic caller.

A books a real technician visit and sends its receipt to the deployment's configured
demo mailbox. B sends a real supervisor alert, then accepts the tester's own case.
C uses a muted headless Chromium Web Audio output to verify an actual playback flush.
Only run these against the operator's authorized connected deployment.
"""
from __future__ import annotations

import argparse
import asyncio
import audioop
import base64
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

if __package__:
    from .verify_voice import KEY_FILE, ROOT, DirectConnection, ProbeError, origin, pcm_input, sanitized
else:
    from verify_voice import KEY_FILE, ROOT, DirectConnection, ProbeError, origin, pcm_input, sanitized

IST = ZoneInfo("Asia/Kolkata")
Doc = dict[str, Any]
LINES = {
    "A": [("Mera AC cooling nahi kar raha, kal subah 10 baje technician bhej do.",
           "मेरा एसी कूलिंग नहीं कर रहा, कल सुबह दस बजे टेक्नीशियन भेज दो।")],
    "B": [("I need a refund of six thousand five hundred rupees.", None),
          ("I am still here waiting on the line.", None)],
    "C": [("Please say hello and ask how you can help today.", None),
          ("Wait and ask me what problem I am seeing.", None)],
}


def make_inputs(scenario: str, directory: Path, files: list[Path]) -> list[bytes]:
    if files and len(files) != len(LINES[scenario]):
        raise ProbeError("Supply one WAV per caller utterance, in order.")
    result = []
    for index, (text, hindi) in enumerate(LINES[scenario]):
        target = directory / f"caller-{index + 1}.wav"
        if files:
            pcm = pcm_input(files[index])
        else:
            if shutil.which("say") and shutil.which("afconvert"):
                with tempfile.TemporaryDirectory() as temp:
                    raw = Path(temp) / "speech.aiff"
                    cmd = ["say", "-r", "173", "-o", str(raw)]
                    if hindi:
                        cmd.extend(["-v", "Lekha"])
                    subprocess.run([*cmd, hindi or text], check=True, capture_output=True, timeout=12)
                    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(raw), str(target)],
                                   check=True, capture_output=True, timeout=10)
            elif shutil.which("espeak-ng"):
                subprocess.run(["espeak-ng", "-s", "157", "-v", "hi" if hindi else "en", "-w", str(target), "--stdin"],
                               input=(hindi or text).encode(), check=True, capture_output=True, timeout=10)
            else:
                raise ProbeError("Provide short --wav files or install local speech synthesis.")
            pcm = pcm_input(target)
        write_wav(target, pcm, 16000)
        result.append(pcm)
    return result


def write_wav(path: Path, pcm: bytes, rate: int) -> None:
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "PCM16"))
        output.writeframes(pcm)


async def until(test: Callable[[], bool], seconds: float, detail: str) -> None:
    try:
        async with asyncio.timeout(seconds):
            while not test():
                await asyncio.sleep(.04)
    except TimeoutError as exc:
        raise ProbeError(detail) from exc


class BrowserSpeaker:
    """A real AudioBufferSourceNode queue, attached to a muted headless browser."""
    def __init__(self, directory: Path):
        self.directory = directory
        self.process: subprocess.Popen[bytes] | None = None
        self.conn: Any = None
        self.seq = 0
        self.lock = asyncio.Lock()

    async def evaluate(self, script: str) -> Any:
        async with self.lock:
            self.seq += 1
            await self.conn.send(json.dumps({"id": self.seq, "method": "Runtime.evaluate",
                "params": {"expression": script, "returnByValue": True, "awaitPromise": True}}))
            async with asyncio.timeout(4):
                while True:
                    msg = json.loads(await self.conn.recv())
                    if msg.get("id") == self.seq:
                        if msg.get("error") or msg["result"].get("exceptionDetails"):
                            raise ProbeError("Muted Chromium Web Audio evaluation failed.")
                        return msg["result"]["result"].get("value")

    async def open(self) -> None:
        mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        chrome = os.getenv("CHROME_BIN") or shutil.which("chromium") or shutil.which("google-chrome") or mac
        if not Path(chrome).is_file():
            raise ProbeError("Scenario C requires Chrome or Chromium; set CHROME_BIN to its executable.")
        self.process = subprocess.Popen([chrome, "--headless=new", "--mute-audio", "--disable-background-networking",
            "--no-first-run", "--disable-sync", "--autoplay-policy=no-user-gesture-required", "--remote-debugging-port=0",
            "--user-data-dir=" + str(self.directory), "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = self.directory / "DevToolsActivePort"
        await until(lambda: port_file.exists() and bool(port_file.read_text().splitlines()), 6, "Headless Chromium did not start.")
        port = int(port_file.read_text().splitlines()[0])
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            pages = (await client.get(f"http://127.0.0.1:{port}/json/list")).json()
        target = next(page["webSocketDebuggerUrl"] for page in pages if page["type"] == "page")
        self.conn = await DirectConnection(target, proxy=None, open_timeout=4, close_timeout=1)
        await self.evaluate("""(async()=>{
          const ac=new AudioContext(); await ac.resume(); let tail=0,first=0; const active=new Set();
          const warm=ac.createBufferSource();warm.buffer=ac.createBuffer(1,24000,24000);warm.connect(ac.destination);
          const initial=ac.currentTime;warm.start();await new Promise((resolve,reject)=>{
            const timeout=setTimeout(()=>{clearInterval(poll);reject(Error("audio clock stopped"))},2500);
            const poll=setInterval(()=>{if(ac.currentTime>initial+.04){clearInterval(poll);clearTimeout(timeout);resolve()}},25)
          });warm.stop();warm.disconnect();
          window.addPcm=(encoded)=>{
            const raw=Uint8Array.from(atob(encoded), c=>c.charCodeAt(0));
            const samples=new Int16Array(raw.buffer); const b=ac.createBuffer(1,samples.length,24000);
            const floats=b.getChannelData(0); for(let i=0;i<samples.length;i++) floats[i]=samples[i]/32768;
            const s=ac.createBufferSource();s.buffer=b;s.connect(ac.destination);
            const t=Math.max(ac.currentTime,tail); if(!active.size) first=t;tail=t+b.duration; active.add(s);s.start(t);
            s.onended=()=>{active.delete(s);s.disconnect()};
          };
          window.stopPcm=()=>{
            const now=ac.currentTime;const prior=active.size;const remaining=Math.max(0,tail-now);
            for(const s of active){s.stop();s.disconnect()}active.clear();tail=now;
            return {stoppedSourceNodes:prior,playedAudioMs:Math.max(0,Math.round((now-first)*1000)),remainingAudioMs:Math.round(remaining*1000),contextState:ac.state};
          };
        })()""")

    async def play(self, pcm: bytes) -> None:
        await self.evaluate("addPcm(" + json.dumps(base64.b64encode(pcm).decode()) + ")")

    async def stop(self) -> Doc:
        return await self.evaluate("stopPcm()")

    async def close(self) -> None:
        if self.conn:
            await self.conn.close()
        if self.process:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, 4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                await asyncio.to_thread(self.process.wait)


class Output:
    def __init__(self, directory: Path, player: BrowserSpeaker | None):
        self.directory, self.player = directory, player
        self.turns: list[Doc] = []
        self.blocks: list[bytearray] = []
        self.controls: list[Doc] = []
        self.done = False
        self.flush_pending = False

    async def read(self, ws: Any) -> None:
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    if not self.turns or len(message) % 2:
                        raise ProbeError("Received PCM without an identified source.")
                    unit = self.turns[-1]
                    self.blocks[-1].extend(message)
                    unit["bytes"] += len(message)
                    if audioop.rms(message, 2) > 12:
                        unit["audibleBytes"] += len(message)
                    if self.player and not self.flush_pending:
                        await self.player.play(message)
                    continue
                event = json.loads(message)
                kind = event.get("type")
                if kind == "audio_start":
                    self.flush_pending = False
                    self.turns.append({"source":event.get("source"),"text":event.get("text"),
                                       "bytes":0,"expectedBytes":event.get("bytes"),"audibleBytes":0,"time":datetime.now(IST).isoformat()})
                    self.blocks.append(bytearray())
                elif kind in {"clear","handoff","taken_over","latency","pong","error","ended","tool_started","tool_completed"}:
                    self.controls.append({k:v for k,v in event.items() if k in {"type","ms","reference","message","callId","name","status","externalId","proofUrl","timestamp"}})
                    if kind == "clear" and self.player:
                        await self.player.stop()
                    if kind == "error":
                        raise ProbeError(sanitized(event.get("message","")))
        finally:
            self.done = True

    def heard(self, after: int = 0) -> bool:
        return any(u["audibleBytes"] >= 480 for u in self.turns[after:])

    def save(self) -> None:
        for i, (unit, pcm) in enumerate(zip(self.turns, self.blocks)):
            name = f"agent-{i+1}.wav"
            write_wav(self.directory / name, bytes(pcm), 24000)
            unit.update(wav=name, sha256=hashlib.sha256(pcm).hexdigest())


async def speak(ws: Any, pcm: bytes) -> None:
    began = time.monotonic()
    for i in range(0,len(pcm),640):
        await ws.send(pcm[i:i+640])
        await asyncio.sleep(max(0, began + (i+640)/32000 - time.monotonic()))
    await ws.send('{"type":"end_input"}')


def safe_receipt(row: Doc) -> Doc:
    result = row.get("payload",{}).get("result",{}) or row
    fields = ("name","externalId","status","success","timestamp","provider","mode","receiptId","slot","ticketId",
              "eventId","messageId","rowNumber","bookingVerified","confirmation","proofUrl","rowId")
    receipt = {k:result[k] for k in fields if result.get(k) is not None}
    receipt.update({k:row[k] for k in ("tool","callId","id") if row.get(k)})
    if result.get("steps"):
        receipt["steps"] = [safe_receipt(item) for item in result["steps"]]
    data = result.get("data") or {}
    for k in ("rowNumber","range","rowId"):
        if k in data and k not in receipt:
            receipt[k] = data[k]
    if receipt.get("proofUrl") and (urlsplit(str(receipt["proofUrl"])).scheme != "https"
                                   or "access_token" in str(receipt["proofUrl"]).lower()):
        receipt.pop("proofUrl")
    return receipt


async def run_scenario(url: str, scenario: str, key: str | None, directory: Path, pcm: list[bytes], player: BrowserSpeaker | None) -> Doc:
    out = Output(directory, player)
    report: Doc = {"scenario":scenario,"sessionsOpened":0,"checks":{},"startedAt":datetime.now(IST).isoformat(),"syntheticUtterances":[s for s,_ in LINES[scenario]],
                   "pcmSentMs":[],"audio":out.turns,"controls":out.controls}
    checks = report["checks"]
    latest: Doc = {}
    watch_states: list[str] = []
    policy_transitions: list[Doc] = []
    inbox_states: list[str] = []
    public_ref = ""
    auth: dict[str,str] = {}
    path = ""
    try:
        async with httpx.AsyncClient(base_url=url, timeout=10, follow_redirects=False) as http:
            health = await http.get("/api/health")
            health.raise_for_status()
            health_json=health.json()
            if (health_json.get("voice")!="configured" or health_json.get("connectors")!="configured"
                    or (urlsplit(url).hostname not in {"127.0.0.1","localhost","::1"} and health_json.get("storage")!="firestore")):
                raise ProbeError("Production verifier requires configured Gemini, connected tools and deployed Firestore.")
            body = {"live": True, "dialect": "HINGLISH" if scenario=="A" else "ENGLISH"}
            if key is None:
                body["judge"] = True
            report["entry"] = "judge" if key is None else "operator"
            issued=await http.post("/api/sessions",headers={"X-Live-Key":key} if key else {}, json=body)
            issued.raise_for_status()
            session=issued.json()
            report["sessionId"]=session["id"]
            auth={"X-Session-Token":session["accessToken"],"X-Session-Id":session["id"]}
            path="/api/sessions/"+session["id"]
            async def watch(endpoint: str, inbox: bool = False) -> None:
                nonlocal latest, public_ref
                async with http.stream("GET",endpoint,headers=auth,timeout=None) as stream:
                    stream.raise_for_status()
                    async for line in stream.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        event=json.loads(line[5:])
                        if inbox:
                            for row in event.get("items",[]):
                                if row.get("sessionId")==session["id"] or (public_ref and row.get("ref")==public_ref):
                                    public_ref=row.get("ref",public_ref)
                                    inbox_states.append(row["status"])
                        else:
                            latest=event
                            watch_states.append(event["status"])
                            for row in event.get("actions",[]):
                                if row.get("tool")=="escalate_to_supervisor":
                                    trace={"id":row["id"],"status":row["status"],"revision":event.get("revision")}
                                    if not policy_transitions or (trace["id"],trace["status"])!=(policy_transitions[-1]["id"],policy_transitions[-1]["status"]):
                                        policy_transitions.append(trace)
                            public_ref=(event.get("escalation") or {}).get("reference") or public_ref

            async def input_turn(ws: Any, index: int) -> None:
                await speak(ws,pcm[index])
                report["pcmSentMs"].append(round(len(pcm[index])/32))
            watchers=[asyncio.create_task(watch(path+"/events"))]
            if scenario=="B":
                watchers.append(asyncio.create_task(watch("/api/supervisor/inbox/events",True)))
            try:
                async with asyncio.timeout(62):
                    ws_url=("wss" if url.startswith("https:") else "ws")+url[url.index(":"):]+"/ws/voice"
                    async with DirectConnection(ws_url,open_timeout=8,close_timeout=2,max_size=1048576) as ws:
                        report["sessionsOpened"]=1
                        await ws.send(json.dumps({"type":"auth","sessionId":session["id"],"token":auth["X-Session-Token"]}))
                        ready=json.loads(await asyncio.wait_for(ws.recv(),15))
                        if ready.get("type")!="ready":
                            raise ProbeError(sanitized(ready.get("message","")))
                        consume=asyncio.create_task(out.read(ws))
                        try:
                            await input_turn(ws,0)
                            if scenario=="A":
                                await until(lambda: any(a.get("tool")=="book_service_visit" and a.get("status")!="Running"
                                                        for a in latest.get("actions",[])),29,"No completed booking receipt arrived.")
                                await until(lambda: any("ticket" in (u["text"] or "").lower() and u["audibleBytes"]>0
                                                        and u["bytes"]==u["expectedBytes"] for u in out.turns),6,"Booking confirmation was not spoken.")
                            elif scenario=="B":
                                await until(lambda: bool(public_ref) and bool(inbox_states) and
                                            any(e["type"]=="handoff" for e in out.controls),15,"Live handoff/inbox event missing.")
                                await until(lambda: (latest.get("escalation") or {}).get("routingStatus") in {"verified","partial"}
                                            and any(public_ref in (u["text"] or "") and u["audibleBytes"]>0 and
                                                    any(w in u["text"].casefold() for w in ("gmail","email"))
                                                    for u in out.turns),15,"Spoken dispatch readback missing.")
                                await input_turn(ws,1)
                                await until(lambda: len([t for t in latest.get("transcript",[]) if t["speaker"]=="caller"])>=2,
                                            6,"Caller could not continue speaking in standby.")
                                checks["connectedAfterEscalation"]=not out.done
                                url_case=f"/api/supervisor/escalations/{public_ref}"
                                detail=await http.get(url_case,headers=auth)
                                detail.raise_for_status()
                                takeover=await http.post(url_case+"/takeover",headers=auth)
                                takeover.raise_for_status()
                                checks["takeoverAccepted"]=takeover.json().get("session",{}).get("status")=="supervisor"
                                await until(lambda: any(e["type"]=="taken_over" for e in out.controls),5,"Caller missed takeover.")
                            else:
                                await until(lambda: out.heard(),10,"Initial spoken response missing.")
                                assert player is not None
                                # Actual Chrome nodes have started playback when we interrupt.
                                await asyncio.sleep(.1)
                                out.flush_pending=True
                                report["browserFlush"]=await player.stop()
                                before=len(out.turns)
                                await ws.send('{"type":"interrupt"}')
                                await input_turn(ws,1)
                                await until(lambda: out.heard(before),10,"No new speech after interruption.")
                                checks["newResponseAfterBargeIn"]=bool(before and out.turns[-1]["text"] and
                                                                       out.turns[-1]["text"]!=out.turns[before-1]["text"])
                            await asyncio.sleep(.25)
                        finally:
                            with contextlib.suppress(Exception):
                                await ws.send('{"type":"stop"}')
                                await asyncio.wait_for(ws.wait_closed(),2)
                            consume.cancel()
                            await asyncio.gather(consume,return_exceptions=True)
            except ProbeError as exc:
                report["error"]=str(exc)
            except Exception as exc:
                report["error"]=type(exc).__name__
            finally:
                for watcher in watchers: watcher.cancel()
                await asyncio.gather(*watchers,return_exceptions=True)
            read=await http.get(path,headers=auth)
            read.raise_for_status()
            latest=read.json()
    except ProbeError as exc:
        report["error"]=str(exc)
    except Exception as exc:
        report["error"]=type(exc).__name__
    out.save()
    report["sessionState"]=latest.get("status")
    report["sessionWatchStates"]=list(dict.fromkeys(watch_states))
    report["inboxWatchStates"]=list(dict.fromkeys(inbox_states))
    report["interruptions"]=latest.get("interruptions")
    report["transcript"]=[{"speaker":t.get("speaker"),"text":t.get("text")} for t in latest.get("transcript",[])]
    report["actions"]=[safe_receipt(a) for a in latest.get("actions",[])]
    checks["nonSilentResponse"]=out.heard()
    checks["transcribedCaller"]=any(t.get("speaker")=="caller" for t in report["transcript"])
    if scenario=="A":
        booking=next((a for a in report["actions"] if a.get("tool")=="book_service_visit"),{})
        call_id=booking.get("callId") or ""
        report["functionCallIdentity"] = ("provider" if call_id and not call_id.startswith("voice-") else
                                          "server-derived (provider omitted ID)" if call_id else "absent")
        expected=datetime.fromisoformat(report["startedAt"]).date()+timedelta(days=1)
        try:
            actual=datetime.fromisoformat(booking.get("slot","")).astimezone(IST)
            checks["tomorrowAtTenIndiaTime"]=actual.date()==expected and (actual.hour,actual.minute)==(10,0)
        except ValueError:
            checks["tomorrowAtTenIndiaTime"]=False
        checks["matchedLiveBooking"]=bool(booking.get("callId") and booking.get("success") is True and booking.get("mode")=="live")
        checks["matchedExecutionControls"] = all(any(
            e["type"]==kind and e.get("callId")==booking.get("callId") and e.get("name")=="book_service_visit"
            for e in out.controls) for kind in ("tool_started", "tool_completed"))
        by_name={a.get("name"):a for a in booking.get("steps",[])}
        checks["externalReceipts"]=all(by_name.get(name,{}).get("success") is True and by_name[name].get("externalId")
                                       for name in ("create_ticket","book_dispatch","append_ledger","create_service_document","send_receipt"))
        checks["rowAndTime"]=bool(booking.get("rowNumber") and booking.get("slot") and booking.get("timestamp"))
        checks["spokenExactReceipt"]=bool(booking.get("confirmation") and any(
            u["text"]==booking["confirmation"] and u["audibleBytes"] and u["bytes"]==u["expectedBytes"] for u in out.turns))
    elif scenario=="B":
        case=latest.get("escalation") or {}
        report["policyActionTransitions"]=policy_transitions
        report["routingTrigger"]=("provider function call" if any(e.get("name")=="escalate_to_supervisor"
                              and e["type"]=="tool_started" for e in out.controls) else "server transcript policy")
        checks["durableEscalationReceipt"]=bool(policy_transitions and any(
            a.get("tool")=="escalate_to_supervisor" and a.get("externalId")==case.get("reference")
            for a in report["actions"]))
        report["escalation"]={k:case.get(k) for k in ("reference","route","reason","routingStatus","alertAccepted","confirmation")}
        routes={r.get("name"):safe_receipt(r) for r in case.get("dispatches",[])}
        report["dispatches"]=routes
        checks["verifiedRefundRoute"]=bool(case.get("reason")=="HIGH_VALUE_REFUND" and case.get("route") and case.get("alertAccepted"))
        checks["liveDeliveryReceipts"]=all(routes.get(k,{}).get("success") is True and routes[k].get("externalId")
                                           and routes[k].get("timestamp") for k in ("gmail","ledger"))
        checks["transcribedDuringStandby"]=len([t for t in report["transcript"] if t["speaker"]=="caller"])>=2
        checks["matchedSpokenHandoff"]=bool(case.get("reference") and any(case["reference"] in (u["text"] or "") and
                    u["audibleBytes"] and case.get("route","") in u["text"] for u in out.turns))
        checks["inboxAndSupervisor"]=bool(inbox_states) and latest.get("status")=="supervisor"
    else:
        flushed=report.get("browserFlush",{})
        checks["activeWebAudioQueueStopped"]=flushed.get("stoppedSourceNodes",0)>0 and flushed.get("remainingAudioMs",0)>0 and flushed.get("playedAudioMs",0)>0
        checks["serverClearedAndRecorded"]=any(e["type"]=="clear" for e in out.controls) and (report["interruptions"] or 0)>0
        checks["neutralCallNoActions"]=not report["actions"]
    report["ok"]="error" not in report and all(checks.values())
    return report


async def main_async(args: argparse.Namespace) -> int:
    url=origin(args.url)
    local=ROOT/".local"/"voice-verification"
    local.mkdir(parents=True,exist_ok=True)
    directory=Path(tempfile.mkdtemp(prefix=f"{args.scenario}-",dir=local))
    pcm=make_inputs(args.scenario,directory,args.wav)
    key=KEY_FILE.read_text().strip() if args.operator else None
    if args.operator and not key:
        raise ProbeError("Local operator key is missing.")
    with tempfile.TemporaryDirectory() as temp:
        player=BrowserSpeaker(Path(temp)) if args.scenario=="C" else None
        try:
            if player: await player.open()
            result=await run_scenario(url,args.scenario,key,directory,pcm,player)
        finally:
            if player: await player.close()
    report_path=directory/"report.json"
    report_path.write_text(json.dumps(result,indent=2,ensure_ascii=False))
    print(json.dumps({"ok":result["ok"],"scenario":args.scenario,"checks":result["checks"],
                      "error":result.get("error"),"report":str(report_path)},ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url",help="Explicit authorized Cloud Run origin (or loopback fixture)")
    parser.add_argument("scenario",choices=tuple(LINES),help="A books a real visit. B notifies and accepts a real case. C tests barge-in.")
    parser.add_argument("--operator",action="store_true",help="Use the private operator key instead of the public judge flow")
    parser.add_argument("--wav",type=Path,action="append",default=[],help="Override local speech synthesis, one short spoken WAV per caller turn.")
    try:
        sys.exit(asyncio.run(main_async(parser.parse_args())))
    except ProbeError as exc:
        print(json.dumps({"ok":False,"error":str(exc)}));sys.exit(1)
    except Exception as exc:
        print(json.dumps({"ok":False,"error":"Local verification setup failed ("+type(exc).__name__+")."}));sys.exit(1)
