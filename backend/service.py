"""Call lifecycle, recoverable sandbox demo and serialized tool reservations."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from typing import cast

import httpx

from vylkor_mcp import TOOLS, ToolError, ToolHub, validated
from vylkor_mcp.common import fingerprint, slot_time
from vylkor_mcp.live import LiveTools
from vylkor_mcp.routing import dispatch

from .operations import CHANNELS, ROUTES, attach_escalation, durable_resource, handoff_phrase, is_connected, normalized, safe_failure, zendesk_configured

from .guardrails import evaluate
from .storage import Doc, Store, now
from .text_intent import intent

STOPPED = {"escalated", "supervisor", "completed", "resolved"}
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
    if doc["status"] in {"completed", "resolved"}:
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
        callback = bool(re.search(r"call me back|call back|callback|ring me back", text, re.I))
        attach_escalation(doc, callback=callback)
        doc["summary"] = "Supervisor review requested. " + " ".join(r["detail"] for r in doc["risks"])


def allow_agent(doc: Doc) -> None:
    if doc["status"] in STOPPED:
        raise DeskError("Autonomous actions are paused for this call.")


def bind_call(doc: Doc, call_id: str | None, name: str, args: Doc) -> None:
    if not call_id:
        return
    key = fingerprint(doc["id"], name, args)
    seen = doc.setdefault("_toolCalls", {})
    if call_id in seen and seen[call_id] != key:
        raise DeskError("This function call ID has a different prior reservation.")
    if call_id not in seen and len(seen) >= 160:
        raise DeskError("Function call ID limit reached.", 429)
    seen[call_id] = key


def payload_for_export(data: Doc) -> Doc:
    # Never silently truncate receipts into JSON that looks complete.
    if len(json.dumps(data, ensure_ascii=False).encode()) > 24_000:
        raise DeskError("Provider result exceeds the audit limit. Reconcile the action with the provider.")
    return data


class Desk:
    def __init__(self, store: Store, demo_delay: float = .36):
        self.store = store
        self.demo_delay = demo_delay
        self._dispatch_tasks: dict[str, asyncio.Task[Doc]] = {}
        self._metric_cache: dict[str, tuple[float, Doc]] = {}

    async def create(self, dialect: str = "AUTO", live: bool = False) -> Doc:
        token = secrets.token_urlsafe(32)
        timestamp = now()
        doc: Doc = dict(id=uid(), createdAt=timestamp, updatedAt=timestamp, status="ready", scenario=None,
                   mode="live" if live else "sandbox", dialect=dialect, transcript=[], actions=[],
                   risks=[], interruptions=0, latencyMs=None, summary="", escalation=None, _storage=self.store.name,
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

    async def input_text(self, sid: str, text: str, turn_id: str | None = None, *, wait_dispatch: bool = True) -> Doc:
        result = await self.change(sid, lambda d: caller_input(d, text[:2400], turn_id), recount=turn_id is None)
        if result.get("escalation") and result["escalation"]["routingStatus"] == "pending":
            task = self._schedule_dispatch(sid)
            if wait_dispatch:
                return await asyncio.shield(task)
        return result

    async def inbox(self, limit: int = 50) -> list[Doc]:
        return await self.store.inbox(max(1, min(100, limit)))

    async def escalation_by_reference(self, ref: str) -> Doc:
        if not re.fullmatch(r"ESC-[0-9A-F]{12}", ref):
            raise KeyError(ref)
        return await self.store.escalation_by_reference(ref)

    async def listen(self, sid: str) -> AsyncGenerator[Doc, None]:
        async with aclosing(self.store.listen(sid)) as stream:
            async for doc in stream:
                yield await self.snapshot(doc)

    async def watch_inbox(self, limit: int = 50) -> AsyncGenerator[list[Doc], None]:
        async with aclosing(self.store.watch_inbox(max(1, min(100, limit)))) as stream:
            async for rows in stream:
                yield rows

    async def supervisor_text(self, sid: str, text: str) -> Doc:
        def send(doc: Doc) -> None:
            if doc["status"] != "supervisor":
                raise DeskError("Accept this call before sending a reply.")
            if not text.strip():
                raise DeskError("Enter a supervisor reply.", 422)
            line(doc, "supervisor", text.strip())
        return await self.change(sid, send)

    async def resolve(self, sid: str) -> Doc:
        def close(doc: Doc) -> None:
            if doc["status"] == "resolved":
                return
            if doc["status"] != "supervisor":
                raise DeskError("Take over the call before resolving it.")
            doc["status"] = "resolved"
            if doc.get("escalation"):
                doc["escalation"].update(status="resolved", updatedAt=now())
            doc["summary"] = "Supervisor resolved the call."
            line(doc, "system", doc["summary"])
        return await self.change(sid, close, recount=True)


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
            if doc["mode"] == "live" and doc["status"] in {"ready", "active"} and not doc.get("_voiceClaim"):
                doc.update(status="active", _voiceClaim=claim)
        result = await self.store.update(sid, begin)
        self._metric_cache.pop("live", None)
        return bool(result.get("_voiceClaim") == claim)

    async def message(self, sid: str, text: str) -> Doc:
        doc = await self.input_text(sid, text)
        if doc["status"] in STOPPED or doc["scenario"]:
            return doc
        current = await self.store.get(sid)
        if current.get("_voiceClaim"):
            return doc
        name, args, reply, pending = intent(current, text)
        if name:
            try:
                result = await self.invoke(sid, name, args)
                reply = str(result.get("confirmation") or "The action could not be verified.")
            except DeskError as exc:
                reply = str(exc)
        def answer(state: Doc) -> None:
            if state["status"] in STOPPED or state.get("_voiceClaim"):
                return
            if pending:
                state["_pendingVisit"] = pending
            else:
                state.pop("_pendingVisit", None)
            line(state, "agent", reply)
        return await self.change(sid, answer)

    async def end_voice(self, sid: str) -> Doc:
        def done(doc: Doc) -> None:
            if doc.get("escalation") and doc.get("_voiceClaim") and doc["escalation"].get("callerConnected", True):
                doc["escalation"].update(callerConnected=False, updatedAt=now())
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
            if doc.get("escalation"):
                doc["escalation"].update(status="accepted", updatedAt=now())
            latest = next((t["text"] for t in reversed(doc["transcript"]) if t["speaker"] == "caller"), "")
            risks = " ".join(r["detail"] for r in doc["risks"])
            doc["summary"] = f"Supervisor has control. Last caller request: {latest} {risks}".strip()
            line(doc, "supervisor", "I have taken over this call and received its transcript and tool history.")
        return await self.change(sid, take)

    def _schedule_dispatch(self, sid: str) -> asyncio.Task[Doc]:
        task = self._dispatch_tasks.get(sid)
        if task is None or task.done():
            task = asyncio.create_task(self._dispatch_routes(sid))
            self._dispatch_tasks[sid] = task
            def discard(done: asyncio.Task[Doc]) -> None:
                if self._dispatch_tasks.get(sid) is done:
                    self._dispatch_tasks.pop(sid, None)
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(discard)
        return task

    async def escalate(self, sid: str, reason: str = "MANUAL_REQUEST", callback: bool = False,
                       *, call_id: str | None = None, model_args: Doc | None = None) -> Doc:
        if reason not in ROUTES:
            raise DeskError("Unknown supervisor route.", 422)
        def enter(doc: Doc) -> None:
            if doc["status"] in {"completed", "resolved"}:
                raise DeskError("This call has ended.")
            if model_args is not None:
                bind_call(doc, call_id, "escalate_to_supervisor", model_args)
                if reason in {"HIGH_VALUE_REFUND", "CUSTOMER_ANGER"}:
                    needed = "refund" if reason == "HIGH_VALUE_REFUND" else "anger"
                    if all(r["kind"] != needed for r in doc["risks"]):
                        raise DeskError("The caller transcript has not met that escalation threshold.")
            attach_escalation(doc, reason, callback)
        await self.store.update(sid, enter)
        return await asyncio.shield(self._schedule_dispatch(sid))

    async def _notify(self, channel: str, doc: Doc) -> Doc:
        case = doc["escalation"]
        if doc["mode"] == "sandbox":
            return {"externalId": "demo-" + fingerprint(doc["id"], channel)[:12], "delivery": "simulated"}
        if not is_connected(doc) or self.store.name != "firestore":
            raise ToolError("Live escalation routing requires Firestore and enabled connectors.")
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            return await dispatch(LiveTools(client, doc["id"]), channel, case, doc)

    async def _dispatch_routes(self, sid: str) -> Doc:
        doc = await self.store.get(sid)
        case = doc["escalation"]
        route_reason = case["reason"]
        channels = ["gmail", "ledger"]
        if zendesk_configured():
            channels.append("zendesk")
        if case.get("callbackRequested"):
            channels.append("calendar")
        async def send(channel: str) -> None:
            attempt = uid()
            def reserve(current: Doc) -> None:
                record = current["escalation"]
                if record["reason"] != route_reason or any(r["name"] == channel and r.get("reason") == route_reason for r in record["dispatches"]):
                    return
                stamp = now()
                record["dispatches"].append({"id": attempt, "name": channel, "reason": route_reason,
                    "provider": CHANNELS[channel], "status": "running", "success": False,
                    "timestamp": stamp, "mode": current["mode"], "externalId": None, "proofUrl": None, "data": {}})
                record["updatedAt"] = stamp
            claimed = await self.store.update(sid, reserve)
            if not any(r["id"] == attempt for r in claimed["escalation"]["dispatches"]):
                return
            try:
                raw = await self._notify(channel, claimed)
                result = normalized(channel, raw, claimed["mode"], CHANNELS[channel])
            except Exception as exc:
                result = {"name": channel, "status": "review_needed", "success": False, "provider": CHANNELS[channel],
                          "externalId": None, "proofUrl": None, "timestamp": now(), "data": {},
                          "error": safe_failure(exc, doc["mode"] == "live")}
            def finish(current: Doc) -> None:
                record = current["escalation"]
                item = next(r for r in record["dispatches"] if r["id"] == attempt)
                item.update(result)
                record["updatedAt"] = now()
            await self.store.update(sid, finish)
        await asyncio.gather(*(send(channel) for channel in channels))
        def settle(current: Doc) -> None:
            record = current["escalation"]
            if record["reason"] != route_reason:
                return
            current_routes = [r for r in record["dispatches"] if r["reason"] == route_reason]
            if any(r["status"] == "running" for r in current_routes) or len(current_routes) < len(channels):
                return
            record["routingStatus"] = "verified" if all(r["success"] for r in current_routes) else "partial"
            accepted = any(r["name"] == "gmail" and r["success"] for r in current_routes)
            record["alertAccepted"] = accepted
            record["confirmation"] = handoff_phrase(current, record, accepted)
            if current["status"] == "escalated":
                current["summary"] = record["confirmation"]
            if current["mode"] == "live":
                key = "escalation/" + record["reason"]
                action = next((a for a in current["actions"] if a.get("requestKey") == key), None)
                if action is None:
                    action = self.action(uid(), "escalate_to_supervisor", {"reason": route_reason}, "live", key)
                    current["actions"].append(action)
                receipt = self._handoff_result(current)
                self._finish_action(action, receipt, "Escalated" if receipt["success"] else "Review needed")
        settled = await self.store.update(sid, settle)
        if settled["escalation"]["reason"] != route_reason or (
                settled["escalation"].get("callbackRequested") and "calendar" not in channels):
            return await self._dispatch_routes(sid)
        return await self.snapshot(settled)

    def _handoff_result(self, doc: Doc) -> Doc:
        case = doc["escalation"]
        proof = next((r.get("proofUrl") for r in case["dispatches"] if r["name"] == "ledger" and r["success"]), None)
        raw = {"externalId": case["reference"], "reference": case["reference"], "route": case["route"], "reason": case["reason"],
               "alertAccepted": case.get("alertAccepted", False), "confirmation": case["confirmation"], "url": proof,
               "proofAccess": "public" if proof else "none", "dispatches": [self._short(r) for r in case["dispatches"]]}
        result = normalized("escalate_to_supervisor", raw, doc["mode"], "Firestore supervisor routing")
        if case.get("routingStatus") != "verified":
            result.update(success=False, status="partial", confirmation=case["confirmation"])
        return result

    @staticmethod
    def _short(item: Doc) -> Doc:
        return {k: item.get(k) for k in ("name", "provider", "success", "status", "externalId", "proofUrl", "timestamp", "error")
                if item.get(k) is not None}

    async def _book(self, sid: str, args: Doc, mode: str) -> Doc:
        parts: list[Doc] = []
        async def step(name: str, inputs: Doc) -> Doc:
            try:
                return await self.invoke(sid, name, inputs, _within_booking=True)
            except DeskError as exc:
                return {"name": name, "success": False, "status": "error", "timestamp": now(), "error": str(exc)}
        ticket = await step("create_ticket", {"appliance": args["appliance"], "issue": "Technician visit requested."})
        parts.append(ticket)
        booking: Doc = {}
        if ticket["success"]:
            tid = ticket["ticketId"]
            booking = await step("book_dispatch", {"ticketId": tid, **({"slot": args["slot"]} if args.get("slot") else {})})
            parts.append(booking)
            if booking["success"]:
                details = {"ticketId": tid, "slot": booking["slot"]}
                parts.extend(await asyncio.gather(
                    step("append_ledger", {**details, "appliance": args["appliance"], "customer": "Service caller"}),
                    step("create_service_document", {**details, "appliance": args["appliance"], "summary": "Verified technician visit."}),
                    step("send_receipt", details)))
        receipt = next((p for p in parts if p.get("name") == "append_ledger" and p["success"]), {})
        email = next((p for p in parts if p.get("name") == "send_receipt" and p["success"]), {})
        document = next((p for p in parts if p.get("name") == "create_service_document" and p["success"]), {})
        outputs = [self._short(r) for r in parts]
        if not booking.get("success"):
            return {"name": "book_service_visit", "mode": mode, "success": False, "status": "error", "timestamp": now(),
                    "externalId": ticket.get("ticketId"), "proofUrl": None, "steps": outputs, "data": {"steps": outputs},
                    "confirmation": "An appointment has not been verified.", "error": parts[-1].get("error", "Booking failed.")}
        complete = all(p["success"] for p in parts)
        local_slot = slot_time(booking["slot"]).strftime("%A %d %B at %I:%M %p").replace(" 0", " ")
        spoken = (f"Visit confirmed for {local_slot} India time. Ticket {ticket['ticketId']}. Event {booking['eventId']}. "
                  + (f"Ledger row {receipt.get('rowNumber', receipt.get('rowId', receipt.get('externalId')))}. " if receipt else "Ledger unverified. ")
                  + ("Gmail accepted the booking receipt." if email else "Email unverified."))
        if not document:
            spoken += " The service policy document could not be verified."
        raw = {"externalId": booking["eventId"], "eventId": booking["eventId"], "ticketId": ticket["ticketId"], "slot": booking["slot"],
               "url": receipt.get("proofUrl") or booking.get("proofUrl"), "proofAccess": "public" if receipt.get("proofUrl") else "owner",
               "steps": outputs, "confirmation": spoken, "bookingVerified": True,
               "rowNumber": receipt.get("rowNumber"), "messageId": email.get("messageId"),
               "documentId": document.get("documentId"), "policySource": document.get("policySource")}
        result = normalized("book_service_visit", raw, mode, "Google Workspace")
        if not complete:
            result.update(success=False, status="partial", error="Calendar booked. One or more subsequent steps require review.")
        return result

    async def _run_provider(self, sid: str, name: str, args: Doc, doc: Doc) -> Doc:
        live = is_connected(doc)
        mode = "live" if live else "sandbox"
        if doc["mode"] == "live" and not live:
            raise ToolError("Live connectors are not enabled for this operator.")
        if name == "book_service_visit":
            return await self._book(sid, args, mode)
        if name == "generate_slides":
            args = {**args, "metrics": await self.metrics(mode, fresh=True)}
        if live and ((name in {"check_appliance_sensors", "soft_reset_appliance"} and not os.getenv("HOME_BRIDGE_URL"))
                     or (name in {"create_ticket", "update_ticket"} and not zendesk_configured())):
            raw = await durable_resource(self.store, name, args, sid)
        else:
            prior = [(sid, a["payload"]["arguments"]["appliance"]) for a in doc["actions"]
                     if a["tool"] == "soft_reset_appliance" and a["mode"] == "sandbox" and a["status"] == "Verified"]
            raw = await ToolHub(live=live, sandbox_resets=prior).execute(name, args, sid)
        if name == "generate_slides":
            raw["metrics"] = args["metrics"]
        return normalized(name, raw, mode, TOOLS[name]["provider"])

    async def invoke(self, sid: str, name: str, args: Doc, call_id: str | None = None, *, _within_booking: bool = False) -> Doc:
        if name not in TOOLS:
            raise DeskError("Unknown tool.", 400)
        if len(json.dumps(args, ensure_ascii=False)) > 4000 or (call_id is not None and len(call_id) > 256):
            raise DeskError("Tool arguments or call ID exceed the limit.", 422)
        if name == "generate_slides":
            args = {**args, "metrics": {"calls": 0, "completed": 0}}
        try:
            args = validated(name, args, sid)
        except ToolError as exc:
            raise DeskError(str(exc), 422) from exc
        if name == "book_dispatch" and not _within_booking:
            state = await self.store.get(sid)
            if state["mode"] == "live":
                ticket = next((a for a in state["actions"] if a["tool"] == "create_ticket" and a.get("success")
                               and a["payload"]["result"].get("ticketId") == args["ticketId"]), None)
                if not ticket:
                    raise DeskError("The call does not own the requested ticket.", 422)
                bundle = {"appliance": ticket["payload"]["arguments"]["appliance"]}
                if args.get("slot"):
                    bundle["slot"] = args["slot"]
                return await self.invoke(sid, "book_service_visit", bundle, call_id=call_id)
        if name == "escalate_to_supervisor":
            return self._handoff_result(await self.escalate(sid, args.get("reason", "MANUAL_REQUEST"), args.get("callback", False),
                                                            call_id=call_id, model_args=args))
        aid = uid()
        reads = {"check_appliance_sensors", "get_warranty", "search_sop"}
        once = {"book_service_visit", "create_ticket", "book_dispatch", "append_ledger", "create_service_document", "send_receipt"}
        semantic = {} if name in once else args
        key = fingerprint(sid, name, semantic) if name not in reads else fingerprint(sid, name, {"observation": call_id or aid})
        def reserve(doc: Doc) -> None:
            allow_agent(doc)
            if doc["scenario"]:
                raise DeskError("The simulator owns this call.")
            bind_call(doc, call_id, name, args)
            if name not in {"get_warranty", "search_sop"}:
                for item in args.values():
                    if isinstance(item, str):
                        for kind, detail in evaluate([item]):
                            if all(r["kind"] != kind for r in doc["risks"]):
                                doc["risks"].append(dict(kind=kind, detail=detail, time=now()))
            if doc["risks"]:
                attach_escalation(doc)
                return
            if args.get("ticketId") and not any(a["tool"] == "create_ticket" and a["payload"].get("result", {}).get("ticketId") == args["ticketId"]
                                                for a in doc["actions"]):
                raise DeskError("That ticket has no verified creation receipt in this call.", 422)
            if doc["mode"] == "live" and "slot" in args and name in {"append_ledger", "send_receipt", "create_service_document"}:
                if not any(a["tool"] == "book_dispatch" and a.get("success")
                           and a["payload"]["result"].get("ticketId") == args.get("ticketId")
                           and a["payload"]["result"].get("slot") == args["slot"] for a in doc["actions"]):
                    raise DeskError("A matching verified Calendar event is required before issuing booking proof.", 422)
            if previous := next((a for a in doc["actions"] if a.get("requestKey") == key), None):
                if name in {"book_service_visit", "book_dispatch"} and any(args.get(k) and previous["payload"]["arguments"].get(k)
                        and args[k] != previous["payload"]["arguments"][k] for k in ("slot", "appliance")):
                    raise DeskError("A different visit was already requested for this call.")
                return
            if len(doc["actions"]) >= 32:
                raise DeskError("Call action limit reached.", 429)
            doc["status"] = "active"
            item = self.action(aid, name, args, doc["mode"], key)
            item["callId"] = call_id
            doc["actions"].append(item)
        doc = await self.store.update(sid, reserve)
        if doc["status"] == "escalated":
            await asyncio.shield(self._schedule_dispatch(sid))
        allow_agent(doc)
        action = next(a for a in doc["actions"] if a["requestKey"] == key)
        if action["id"] != aid:
            if action["status"] == "Running":
                raise DeskError("This action is already in progress. Await its verified receipt.")
            result = action["payload"].get("result", {})
            if result.get("status") in {"partial", "error"}:
                return copy.deepcopy(result)
            if action["status"] in {"Failed", "Review needed"}:
                raise DeskError("This action already has an attempt. Reconcile the receipt before retrying.")
            return copy.deepcopy(result)
        try:
            allow_agent(await self.store.get(sid))
            result = payload_for_export(await self._run_provider(sid, name, args, doc))
            status = TOOLS[name]["status"] if result["success"] else "Review needed"
        except Exception as exc:
            msg = safe_failure(exc, doc["mode"] == "live")
            result = {"name": name, "mode": doc["mode"], "success": False, "status": "error", "timestamp": now(), "data": {},
                      "externalId": None, "proofUrl": None, "error": msg, "confirmation": "The action could not be verified."}
            status = "Review needed" if doc["mode"] == "live" else "Failed"
        def finish(current: Doc) -> None:
            item = next(a for a in current["actions"] if a["id"] == aid)
            self._finish_action(item, result, status)
        await self.store.update(sid, finish)
        return cast(Doc, result)

    @staticmethod
    def _finish_action(item: Doc, result: Doc, status: str) -> None:
        if item["tool"] == "generate_slides" and "metrics" in result:
            item["payload"]["arguments"]["metrics"] = result["metrics"]
        item.update(status=status, provider=result.get("provider", item["provider"]), success=result["success"],
                    externalId=result.get("externalId"), proofUrl=result.get("proofUrl"), timestamp=result["timestamp"],
                    data=result.get("data", {}), payload={"arguments": item["payload"]["arguments"], "result": result})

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
                    raw = payload_for_export(await ToolHub(live=False).execute(tool, args, sid))
                    result = normalized(tool, raw, "sandbox", TOOLS[tool]["provider"])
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
                    if failure:
                        item.update(status="Failed", success=False, timestamp=now(), payload={"arguments": args, "result": {"error": failure}})
                        doc.update(status="escalated", summary="Sandbox action failed. Review the execution receipt.")
                    else:
                        self._finish_action(item, result, TOOLS[tool]["status"])
                else:
                    doc["actions"].append(self.action(uid(), tool, args, "sandbox"))
            else:
                receipt = next(a["payload"]["result"] for a in doc["actions"] if a["tool"] == "create_ticket")
                doc.update(status="completed", _fixed=False,
                           summary=f"Ticket {receipt['ticketId']}. Technician booked for 10 AM IST. Receipt and weekly deck prepared.")
                line(doc, "agent", "Kal subah 10 baje technician booked hai. Confirmation aur service receipt tayyar hain.")
            doc["_step"] += 1
            doc["_next"] = time.time() + self.demo_delay
        snapshot = await self.change(sid, tick, recount=not tool_phase and step >= 4)
        if snapshot.get("escalation") and snapshot["escalation"]["routingStatus"] == "pending":
            return await asyncio.shield(self._schedule_dispatch(sid))
        return snapshot

    async def slides(self, sid: str) -> Doc:
        doc = await self.store.get(sid)
        deck = next((a["payload"]["result"] for a in reversed(doc["actions"])
                     if a["tool"] == "generate_slides" and a["status"] == TOOLS["generate_slides"]["status"]), None)
        if deck and isinstance(deck.get("slides"), list):
            return dict(deck)
        return await ToolHub(live=False).execute("generate_slides",
            {"metrics": await self.metrics(doc["mode"], fresh=True)}, sid)
