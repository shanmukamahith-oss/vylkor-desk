"""Call lifecycle, recoverable sandbox demo and serialized tool reservations."""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from collections.abc import Callable

from vylkor_mcp import TOOLS, ToolError, ToolHub

from .guardrails import evaluate
from .storage import Doc, Store, now

STOPPED = {"escalated", "supervisor", "completed"}
DEMO_TOOLS = ("check_appliance_sensors", "soft_reset_appliance", "create_ticket", "book_dispatch",
              "get_warranty", "append_ledger", "send_receipt", "generate_slides")


class DeskError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def uid() -> str:
    return uuid.uuid4().hex


def line(doc: Doc, speaker: str, text: str, turn: str | None = None) -> None:
    if len(doc["transcript"]) >= 160:
        raise DeskError("This call has reached its transcript limit. Start a new call.", 429)
    doc["transcript"].append(dict(id=turn or uid(), speaker=speaker, text=text[:2400], time=now()))


def caller_input(doc: Doc, text: str, turn_id: str | None = None) -> None:
    if doc["status"] == "completed":
        raise DeskError("This call is complete.")
    if doc["status"] == "ready":
        doc["status"] = "active"
    previous = next((t for t in reversed(doc["transcript"])
                     if turn_id and t["id"] == turn_id and t["speaker"] == "caller"), None)
    if previous is None:
        line(doc, "caller", text, turn_id)
    else:
        previous["text"] = text[:2400]
    turns = [t["text"] for t in doc["transcript"] if t["speaker"] == "caller"]
    for kind, detail in evaluate(turns):
        if all(r["kind"] != kind for r in doc["risks"]):
            doc["risks"].append(dict(kind=kind, detail=detail, time=now()))
    if doc["risks"] and doc["status"] != "supervisor":
        doc["status"] = "escalated"
        doc["summary"] = "Supervisor review requested. " + " ".join(r["detail"] for r in doc["risks"])


def allow_agent(doc: Doc) -> None:
    if doc["status"] in STOPPED:
        raise DeskError("Autonomous actions are paused for this call.")


def payload_for_export(data: Doc) -> Doc:
    # Never silently truncate receipts into JSON that looks complete.
    if len(json.dumps(data, ensure_ascii=False).encode()) > 24_000:
        raise DeskError("Provider result exceeds the audit limit. Reconcile the action with the provider.")
    return data


class Desk:
    def __init__(self, store: Store, demo_delay: float = .36):
        self.store = store
        self.demo_delay = demo_delay
        self._metric_cache: dict[str, tuple[float, Doc]] = {}

    async def create(self, dialect: str = "AUTO", live: bool = False) -> Doc:
        token = secrets.token_urlsafe(32)
        timestamp = now()
        doc: Doc = dict(id=uid(), createdAt=timestamp, updatedAt=timestamp, status="ready", scenario=None,
                   mode="live" if live else "sandbox", dialect=dialect, transcript=[], actions=[],
                   risks=[], interruptions=0, latencyMs=None, summary="",
                   _token=hashlib.sha256(token.encode()).hexdigest(), _rev=0, _fixed=None,
                   _latencySum=0, _latencyCount=0, _step=0, _next=0.0)
        await self.store.create(doc)
        return {**await self.snapshot(doc), "accessToken": token}

    async def authorize(self, sid: str, token: str) -> bool:
        if len(sid) != 32 or not all(c in "0123456789abcdef" for c in sid) or not token:
            return False
        try:
            doc = await self.store.get(sid)
        except KeyError:
            return False
        return hmac.compare_digest(doc["_token"], hashlib.sha256(token.encode()).hexdigest())

    async def metrics(self, mode: str, fresh: bool = False) -> Doc:
        cached = self._metric_cache.get(mode)
        if cached and not fresh and time.monotonic() - cached[0] < 15:
            return cached[1]
        c = await self.store.totals(mode)
        metrics = dict(calls=c.get("calls", 0), completed=c.get("completed", 0),
                       firstContactFixPct=round(100 * c.get("fixed", 0) / c["knownOutcomes"]) if c.get("knownOutcomes") else None,
                       avgLatencyMs=round(c["latencySum"] / c["latencyCount"]) if c.get("latencyCount") else None)
        self._metric_cache[mode] = (time.monotonic(), metrics)
        return metrics

    async def snapshot(self, doc: Doc) -> Doc:
        return {**{k: v for k, v in doc.items() if not k.startswith("_")},
                "revision": doc["_rev"], "metrics": await self.metrics(doc["mode"])}

    async def get(self, sid: str) -> Doc:
        return await self.snapshot(await self.store.get(sid))

    async def change(self, sid: str, fn: Callable[[Doc], None], *, recount: bool = False) -> Doc:
        doc = await self.store.update(sid, fn)
        if recount:
            self._metric_cache.pop(doc["mode"], None)
        return await self.snapshot(doc)

    async def input_text(self, sid: str, text: str, turn_id: str | None = None) -> Doc:
        return await self.change(sid, lambda d: caller_input(d, text[:2400], turn_id), recount=turn_id is None)

    async def agent_text(self, sid: str, text: str) -> Doc:
        def record(doc: Doc) -> None:
            allow_agent(doc)
            line(doc, "agent", text)
        return await self.change(sid, record)

    async def interrupt(self, sid: str) -> Doc:
        def record(doc: Doc) -> None:
            allow_agent(doc)
            doc["interruptions"] += 1
        return await self.change(sid, record)

    async def latency(self, sid: str, ms: float) -> Doc:
        def record(doc: Doc) -> None:
            allow_agent(doc)
            value = max(0, min(300000, round(ms)))
            doc["latencyMs"] = value
            doc["_latencySum"] += value
            doc["_latencyCount"] += 1
        return await self.change(sid, record, recount=True)

    async def start_voice(self, sid: str) -> bool:
        claim = uid()
        def begin(doc: Doc) -> None:
            if doc["mode"] == "live" and doc["status"] == "ready":
                doc.update(status="active", _voiceClaim=claim)
        result = await self.store.update(sid, begin)
        self._metric_cache.pop("live", None)
        return bool(result.get("_voiceClaim") == claim)

    async def message(self, sid: str, text: str) -> Doc:
        doc = await self.input_text(sid, text)
        if doc["status"] in STOPPED or doc["scenario"] or doc["mode"] == "live":
            return doc
        history = " ".join(t["text"] for t in doc["transcript"] if t["speaker"] == "caller").lower()
        names = {"ac": "AC", "air conditioner": "AC", "fridge": "refrigerator", "refrigerator": "refrigerator",
                 "washing machine": "washing machine", "washer": "washing machine"}
        found = re.findall(r"\b(?:" + "|".join(names) + r")\b", history)
        if not found:
            reply = "Which appliance needs service — AC, refrigerator, or washing machine?"
        else:
            appliance = names[found[-1]]
            tool = "get_warranty" if re.search("warranty|guarantee|cover", text, re.I) else "search_sop"
            result = await self.invoke(sid, tool, {"appliance": appliance, "query": text[:400]})
            source = result["sources"][0]
            reply = f'{source["excerpt"]} (Demo source: {source["title"]})'
        return await self.agent_text(sid, reply)

    async def end_voice(self, sid: str) -> Doc:
        def done(doc: Doc) -> None:
            if doc["status"] == "active":
                doc["status"] = "completed"
                doc["summary"] = "Voice call ended. " + str(len(doc["actions"])) + " audited tool actions."
                dispatched = any(a["tool"] == "book_dispatch" and a["status"] == "Booked" for a in doc["actions"])
                if dispatched:
                    doc["_fixed"] = False
                elif any(t["speaker"] == "caller" and t["text"].strip().lower().rstrip(".!") in
                         {"it works now", "it is working now", "the issue is resolved", "ab theek hai"}
                         for t in doc["transcript"]):
                    doc["_fixed"] = True
        return await self.change(sid, done, recount=True)

    async def takeover(self, sid: str) -> Doc:
        def take(doc: Doc) -> None:
            if doc["status"] == "supervisor":
                return
            if doc["status"] not in {"escalated", "active"}:
                raise DeskError("Begin a call before taking it over.")
            doc["status"] = "supervisor"
            latest = next((t["text"] for t in reversed(doc["transcript"]) if t["speaker"] == "caller"), "")
            risks = " ".join(r["detail"] for r in doc["risks"])
            doc["summary"] = f"Supervisor has control. Last caller request: {latest} {risks}".strip()
            line(doc, "supervisor", "I have taken over this call and received its transcript and tool history.")
        return await self.change(sid, take)

    async def invoke(self, sid: str, name: str, args: Doc) -> Doc:
        if name not in TOOLS:
            raise DeskError("Unknown tool.", 400)
        if len(json.dumps(args, ensure_ascii=False)) > 4000:
            raise DeskError("Tool parameters are too large.", 422)
        key = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
        aid = uid()
        if name in {"check_appliance_sensors", "get_warranty", "search_sop"}:
            key = aid  # A new observation can differ after a service action.
        def reserve(doc: Doc) -> None:
            allow_agent(doc)
            if doc["scenario"]:
                raise DeskError("The simulator owns this call.")
            # Check model-provided text before any side effect as well as at transcript intake.
            for item in args.values():
                if isinstance(item, str):
                    for kind, detail in evaluate([item]):
                        if all(r["kind"] != kind for r in doc["risks"]):
                            doc["risks"].append(dict(kind=kind, detail=detail, time=now()))
            if doc["risks"]:
                doc["status"] = "escalated"
                doc["summary"] = " ".join(r["detail"] for r in doc["risks"])
                return
            if args.get("ticketId") and not any(
                a["tool"] == "create_ticket" and a["payload"].get("result", {}).get("ticketId") == args["ticketId"]
                for a in doc["actions"]
            ):
                raise DeskError("That ticket has no verified creation receipt in this call.", 422)
            if any(a.get("requestKey") == key for a in doc["actions"]):
                return
            if len(doc["actions"]) >= 24:
                raise DeskError("Call action limit reached.", 429)
            doc["status"] = "active"
            live = doc["mode"] == "live" and os.getenv("VYLKOR_CONNECTORS") == "live"
            doc["actions"].append(self.action(aid, name, args, "live" if live else "sandbox", key))
        doc = await self.store.update(sid, reserve)
        allow_agent(doc)
        action = next(a for a in doc["actions"] if a["requestKey"] == key)
        if action["id"] != aid:
            if action["status"] in {"Running", "Failed", "Review needed"}:
                raise DeskError("This action already has an attempt. Check its receipt before retrying.")
            return copy.deepcopy(action["payload"]["result"])
        live = action["mode"] == "live"
        try:
            # Recheck immediately before the provider request in case a takeover arrived.
            allow_agent(await self.store.get(sid))
            if name == "generate_slides":
                args = {**args, "metrics": await self.metrics(doc["mode"], fresh=True)}
            prior_resets = [(sid, a["payload"]["arguments"]["appliance"]) for a in doc["actions"]
                            if a["tool"] == "soft_reset_appliance" and a["mode"] == "sandbox" and a["status"] == "Verified"]
            result = payload_for_export(await ToolHub(live=live, sandbox_resets=prior_resets).execute(name, args, sid))
            status = TOOLS[name]["status"]
        except Exception as exc:
            status = "Review needed" if live else "Failed"
            result = {"error": str(exc)[:300] if isinstance(exc, ToolError) or not live else
                      "Provider action could not be verified. Review before retrying."}
        def finish(current: Doc) -> None:
            item = next(a for a in current["actions"] if a["id"] == aid)
            item.update(status=status, payload={"arguments": args, "result": result})
        await self.store.update(sid, finish)
        if status in {"Failed", "Review needed"}:
            raise DeskError(result["error"], 502)
        return result

    @staticmethod
    def action(aid: str, name: str, args: Doc, mode: str, key: str = "") -> Doc:
        spec = TOOLS[name]
        return dict(id=aid, tool=name, provider=spec["provider"], label=spec["label"],
                    status="Running", mode=mode, time=now(), requestKey=key, payload={"arguments": args})

    async def start_demo(self, sid: str, scenario: str) -> Doc:
        def start(doc: Doc) -> None:
            if doc["status"] != "ready" or doc["mode"] != "sandbox" or scenario not in {"golden", "escalation"}:
                raise DeskError("Start the simulator in a fresh sandbox session.")
            doc.update(status="active", scenario=scenario, dialect="HINGLISH")
            doc["_next"] = time.time()
            doc["summary"] = "Appliance service demo in progress."
        return await self.change(sid, start, recount=True)

    def demo_args(self, doc: Doc, name: str, metrics: Doc) -> Doc:
        results = {a["tool"]: a["payload"].get("result", {}) for a in doc["actions"]}
        ticket = results.get("create_ticket", {}).get("ticketId", "")
        slot = results.get("book_dispatch", {}).get("slot", "")
        base = {"appliance": "AC"}
        if name == "create_ticket":
            return {**base, "issue": "AC cooling nahi kar raha", "customer": "Demo caller"}
        if name == "book_dispatch":
            return {"ticketId": ticket}
        if name == "append_ledger":
            return {**base, "ticketId": ticket, "customer": "Demo caller", "slot": slot, "cost": 0}
        if name == "send_receipt":
            return {"ticketId": ticket, "slot": slot, "customer": "Demo caller"}
        if name == "generate_slides":
            return {"metrics": metrics}
        return base

    async def advance(self, sid: str) -> Doc:
        """Persist each transition so a new Cloud Run instance can resume the simulator."""
        original = await self.store.get(sid)
        if not original["scenario"] or original["status"] != "active" or original["_next"] > time.time():
            return await self.snapshot(original)
        step = original["_step"]
        tool_index = (step - 4) // 2
        tool_phase = original["scenario"] == "golden" and 0 <= tool_index < len(DEMO_TOOLS)
        finish_action = tool_phase and (step - 4) % 2 == 1
        args: Doc = {}
        result: Doc = {}
        failure: str | None = None
        tool = DEMO_TOOLS[tool_index] if tool_phase else ""
        if tool_phase:
            args = self.demo_args(original, tool, await self.metrics("sandbox", fresh=tool == "generate_slides"))
            if finish_action:
                try:
                    result = payload_for_export(await ToolHub(live=False).execute(tool, args, sid))
                except Exception as exc:
                    failure = str(exc)[:240]
        def tick(doc: Doc) -> None:
            if doc["_step"] != step or doc["status"] != "active":
                return
            if doc["scenario"] == "escalation":
                caller_input(doc, "Mujhe ₹6,500 refund chahiye. There is a burning smell from the AC.")
                line(doc, "system", "Autonomous actions paused. Supervisor requested.")
            elif step == 0:
                caller_input(doc, "Mera AC cooling nahi kar raha.")
            elif step == 1:
                line(doc, "agent", "Samajh gaya. Main AC ke sensors check kar raha hoon…")
            elif step == 2:
                doc["interruptions"] += 1
                caller_input(doc, "Wait — kal subah 10 baje bhejo.")
            elif step == 3:
                line(doc, "agent", "Theek hai. Main warranty dekhkar kal 10 baje ki service book karta hoon.")
            elif tool_phase:
                if finish_action:
                    item = doc["actions"][-1]
                    item.update(status="Failed" if failure else TOOLS[tool]["status"],
                                payload={"arguments": args, "result": {"error": failure} if failure else result})
                    if failure:
                        doc.update(status="escalated", summary="Sandbox action failed. Review the execution receipt.")
                else:
                    doc["actions"].append(self.action(uid(), tool, args, "sandbox"))
            else:
                receipt = next(a["payload"]["result"] for a in doc["actions"] if a["tool"] == "create_ticket")
                doc.update(status="completed", _fixed=False,
                           summary=f"Ticket {receipt['ticketId']}. Technician booked for 10 AM IST. Receipt and weekly deck prepared.")
                line(doc, "agent", "Kal subah 10 baje technician booked hai. Confirmation aur service receipt tayyar hain.")
            doc["_step"] += 1
            doc["_next"] = time.time() + self.demo_delay
        return await self.change(sid, tick, recount=not tool_phase and step >= 4)

    async def slides(self, sid: str) -> Doc:
        doc = await self.store.get(sid)
        deck = next((a["payload"]["result"] for a in reversed(doc["actions"])
                     if a["tool"] == "generate_slides" and a["status"] == TOOLS["generate_slides"]["status"]), None)
        if deck and isinstance(deck.get("slides"), list):
            return dict(deck)
        return await ToolHub(live=False).execute("generate_slides",
            {"metrics": await self.metrics(doc["mode"], fresh=True)}, sid)
