"""Call lifecycle, customer workflows and durable tool reservations."""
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
from vylkor_mcp.common import IST, fingerprint, public_ref, slides_from_metrics, slot_time
from datetime import datetime, timedelta
from vylkor_mcp.live import LiveTools
from vylkor_mcp.search import booking_policy
from vylkor_mcp.routing import dispatch
from vylkor_mcp.zendesk import Zendesk, enabled as zendesk_enabled

from .operations import CHANNELS, ROUTES, attach_escalation, durable_resource, handoff_phrase, is_connected, normalized, safe_failure

from .customer_auth import read as read_user_resource
from .devices import diagnose_or_reset
from .guardrails import evaluate
from .storage import Doc, Store, now
from .text_intent import CANCEL, confirmed, intent, resolved_text

STOPPED = {"escalated", "supervisor", "completed", "resolved"}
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
    if previous is not None and doc.get("sourceChannel") == "google-cx" and previous["text"] != text[:2400]:
        raise DeskError("This telephone turn was already recorded.", 409)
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


def new_call_document(sid: str, dialect: str, profile: Doc, recent: list[Doc], storage: str, token: str) -> Doc:
    timestamp = now()
    return dict(id=sid, createdAt=timestamp, updatedAt=timestamp, status="ready", customerUid=str(profile.get("uid","")), customerProfile=profile, recentRecords=recent[:8],
               mode="live", dialect=dialect, transcript=[], actions=[],
               risks=[], interruptions=0, latencyMs=None, summary="", escalation=None, _storage=storage,
               _token=hashlib.sha256(token.encode()).hexdigest(), _rev=0, _fixed=None,
               _latencySum=0, _latencyCount=0, modelFirstByteMs=None, workspaceToolMs=None)


class Desk:
    def __init__(self, store: Store):
        self.store = store
        self._dispatch_tasks: dict[str, asyncio.Task[Doc]] = {}
        self._metric_cache: dict[str, tuple[float, Doc]] = {}

    async def create(self, dialect: str = "AUTO", live: bool = True, *, customer_profile: Doc | None = None) -> Doc:
        if not live:
            raise DeskError("Service requires live providers.", 422)
        profile = copy.deepcopy(customer_profile or {})
        owner = str(profile.get("uid", ""))
        recent = await self.store.read_customer_records(owner) if owner else []
        token = secrets.token_urlsafe(32)
        doc = new_call_document(uid(), dialect, profile, recent, self.store.name, token)
        await self.store.create(doc)
        return {**await self.snapshot(doc), "accessToken": token}

    async def rejoin(self, reference: str, owner: str) -> Doc:
        try:
            case = await self.escalation_by_reference(reference)
            if not owner or case.get("customerUid") != owner:
                raise KeyError(reference)
            token = secrets.token_urlsafe(32)
            def rotate(doc: Doc) -> None:
                current = doc.get("escalation") or {}
                if doc.get("customerUid") != owner or current.get("reference") != reference:
                    raise KeyError(reference)
                if (doc.get("mode") != "live" or doc["status"] != "escalated" or current.get("status") != "waiting"
                        or current.get("callerConnected") is not False or doc.get("_voiceClaim")):
                    raise DeskError("This case is already connected or is no longer waiting for a supervisor.")
                doc["_token"] = hashlib.sha256(token.encode()).hexdigest()
                doc["_rejoinUntil"] = time.time() + 120
            updated = await self.store.update(case["sessionId"], rotate)
        except KeyError:
            raise DeskError("Escalation unavailable.", 404) from None
        return {**await self.snapshot(updated), "accessToken": token}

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
        c = await self.store.totals("customer")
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

    async def latency(self, sid: str, ms: float, kind: str = "audio") -> Doc:
        def record(doc: Doc) -> None:
            allow_agent(doc)
            value = max(0, min(300000, round(ms)))
            doc["latencyMs"] = value
            doc["modelFirstByteMs"] = value
            doc["modelFirstByteKind"] = kind
            doc["_latencySum"] += value
            doc["_latencyCount"] += 1
        return await self.change(sid, record, recount=True)

    async def start_voice(self, sid: str, token: str = "") -> bool:
        claim = uid()
        def begin(doc: Doc) -> None:
            if doc["mode"] != "live" or doc.get("_voiceClaim"):
                return
            if token and not hmac.compare_digest(doc["_token"], hashlib.sha256(token.encode()).hexdigest()):
                return
            if doc["status"] in {"ready", "active"}:
                doc.update(status="active", _voiceClaim=claim)
                return
            case = doc.get("escalation") or {}
            if (token and doc["status"] == "escalated" and case.get("status") == "waiting"
                    and case.get("callerConnected") is False and doc.get("_rejoinUntil", 0) >= time.time()):
                doc.pop("_rejoinUntil")
                doc["_voiceClaim"] = claim
                case.update(callerConnected=True, updatedAt=now())
        result = await self.store.update(sid, begin)
        self._metric_cache.pop("live", None)
        return bool(result.get("_voiceClaim") == claim)

    async def message(self, sid: str, text: str) -> Doc:
        doc = await self.input_text(sid, text)
        if doc["status"] in STOPPED:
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
            if CANCEL.search(text):
                state.pop("_visitOffer", None)
            line(state, "agent", reply)
            if name == "record_first_contact_fix" and state.get("_fixed"):
                state.update(status="completed", summary=reply)
        return await self.change(sid, answer)

    async def end_voice(self, sid: str, token: str = "") -> Doc:
        def done(doc: Doc) -> None:
            if token and not hmac.compare_digest(doc["_token"], hashlib.sha256(token.encode()).hexdigest()):
                return
            if doc.get("sourceChannel") == "google-cx":
                doc["_phoneEnded"] = True
                if doc["status"] == "ready":
                    doc["status"] = "completed"
            if doc.get("escalation") and (doc.get("_voiceClaim") or doc.get("_phoneEnded")) and doc["escalation"].get("callerConnected", True):
                doc["escalation"].update(callerConnected=False, updatedAt=now())
            if doc["status"] == "active":
                doc["status"] = "completed"
                doc["summary"] = "Voice call ended. " + str(len(doc["actions"])) + " audited tool actions."
                dispatched = any(a["tool"] == "book_dispatch" and a.get("success") for a in doc["actions"])
                if dispatched:
                    doc["_fixed"] = False
                elif doc.get("_fixed") is not True:
                    # An unconfirmed result must stay unknown when the call ends.
                    doc["_fixed"] = None
            doc.pop("_voiceClaim", None)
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
        if not is_connected(doc) or self.store.name != "firestore":
            raise ToolError("Live escalation routing requires Firestore and enabled connectors.")
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            return await dispatch(LiveTools(client, doc["id"]), channel, case, doc)

    async def _dispatch_routes(self, sid: str) -> Doc:
        doc = await self.store.get(sid)
        case = doc["escalation"]
        route_reason = case["reason"]
        channels = ["gmail", "ledger"]
        if zendesk_enabled():
            channels.append("zendesk")
        if case.get("callbackRequested"):
            channels.append("calendar")
        async def send(channel: str) -> None:
            attempt = uid()
            def reserve(current: Doc) -> None:
                record = current["escalation"]
                if record["reason"] != route_reason or any(r["name"] == channel and r.get("reason") == route_reason for r in record["dispatches"]):
                    return
                if channel == "zendesk" and any(r["name"] == "zendesk" and r["status"] == "running"
                                                 for r in record["dispatches"]):
                    # The original sender will dispatch the upgraded route after its ticket readback.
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
                if channel == "zendesk" and not raw.get("routingVerified"):
                    result.update(status="partial", success=False,
                                  error=f"Verify the Zendesk priority, tags and assignment to {case['route']}.")
            except Exception as exc:
                result = {"name": channel, "status": "review_needed", "success": False, "provider": CHANNELS[channel],
                          "externalId": None, "proofUrl": None, "timestamp": now(), "data": {},
                          "error": safe_failure(exc, doc["mode"] == "live")}
            def finish(current: Doc) -> None:
                record = current["escalation"]
                item = next(r for r in record["dispatches"] if r["id"] == attempt)
                item.update(result)
                if channel == "zendesk" and result.get("zendeskTicketId"):
                    for field in ("zendeskTicketId", "zendeskTenant", "zendeskExternalId"):
                        record[field] = result[field]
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

    async def _prepare_visit(self, sid: str, args: Doc, doc: Doc) -> Doc:
        owner = doc.get("customerUid")
        profile = await read_user_resource(self.store,"users",str(owner)) if owner else {}
        if (not owner or profile.get("uid") != owner or not profile.get("email") or
                profile["email"] != (doc.get("customerProfile") or {}).get("email")):
            raise ToolError("Sign in and complete your service profile before booking.")
        address = profile.get("address") or {}
        missing = [k for k in ("name", "email", "phone") if not profile.get(k)]
        missing += [k for k in ("line1", "city", "state", "pincode") if not address.get(k)]
        if missing:
            raise ToolError("Complete these fields in My Profile: " + ", ".join(missing) + ".")
        slot = slot_time(args["slot"])
        if slot <= datetime.now(IST):
            raise ToolError("Choose a future specialist appointment.")
        turns = [t for t in doc["transcript"] if t["speaker"] == "caller"]
        if len(turns) < 2 or not any(t["speaker"] == "agent" for t in doc["transcript"]):
            raise ToolError("Ask the customer a diagnostic question and confirm their preferred appointment time.")
        ref = public_ref(sid)
        offer = {"arguments":args, "callerTurn":turns[-1]["id"], "callerCount":len(turns), "profileVersion":fingerprint(sid,"contact",profile)}
        await self.store.update(sid, lambda current: current.update(_visitOffer=offer, customerProfile=profile))
        return {"externalId":ref, "confirmation":f"I have your service address in {address['city']} and phone ending in {profile['phone'][-4:]}. "
                + f"Shall I book the technical specialist there for {slot.strftime('%d %B at %I:%M %p')} India time?",
                "slot":args["slot"], "appliance":args["appliance"], "bookingVerified":False}

    async def _record_resolution(self, sid: str, args: Doc, doc: Doc) -> Doc:
        owner = doc.get("customerUid")
        if not owner or self.store.name != "firestore":
            raise ToolError("A signed-in service session and Firestore are required.")
        def apply(state: Doc) -> None:
            turns = [t for t in state["transcript"] if t["speaker"] == "caller"]
            if state.get("escalation") or any(a["tool"] == "book_dispatch" and a.get("success") for a in state["actions"]):
                raise ToolError("A referred or escalated case cannot count as a first-contact fix.")
            latest = turns[-1]["text"] if turns else ""
            asked = any(t["speaker"] == "agent" and re.search(r"fix|resolv|work|help|ठीक|theek|thik|சரி|சரியா",t["text"],re.I) for t in state["transcript"][-5:])
            if len(turns)<2 or not any(t["speaker"]=="agent" for t in state["transcript"]) or not (resolved_text(latest) or asked and confirmed(latest)):
                raise ToolError("Ask whether the issue is resolved and wait for the customer's confirmation.")
            state.update(_fixed=True, summary="Customer confirmed first-contact resolution.")
        final = await self.store.update(sid,apply)
        ticket = next((a["payload"]["result"]["ticketId"] for a in final["actions"] if a["tool"]=="create_ticket" and a.get("success")),None)
        if ticket:
            def close(record: Doc) -> None:
                if record.get("customerUid") != owner:
                    raise ToolError("Ticket ownership could not be verified.")
                record.update(state="resolved", updatedAt=now(), latestUpdate=args["resolution"])
            await self.store.resource("tickets",ticket,close)
        return {"externalId":ticket or public_ref(sid), "confirmation":"I have recorded that your issue was resolved during this contact.", "firstContactFix":True}

    async def _ticket_status(self, args: Doc, doc: Doc) -> Doc:
        owner = doc.get("customerUid")
        if not owner or self.store.name != "firestore":
            raise ToolError("Sign in to look up your Firestore service history.")
        email = str(doc.get("customerProfile", {}).get("email", ""))
        if args.get("user_email") and args["user_email"].casefold() != email.casefold():
            raise ToolError("You can look up only records for your signed-in account.")
        reference = args.get("ticket_id")
        rows = await self.store.read_customer_records(owner, reference)
        requested_kind = ""
        if not reference:
            query = next((row["text"].casefold() for row in reversed(doc["transcript"]) if row.get("speaker") == "caller"), "")
            if re.search(r"\b(?:booking|appointment|visit)\b", query):
                requested_kind = "booking"
            elif re.search(r"\b(?:escalation|refund)\b", query):
                requested_kind = "escalation"
            elif re.search(r"\bticket\b", query):
                requested_kind = "ticket"
        selected = next((r for r in rows if not requested_kind or r["kind"] == requested_kind), None)
        if selected is None:
            return {"externalId":public_ref(doc["id"]), "found":False, "records":[],
                    "confirmation":"I found no matching service record in your signed-in account."}
        related = [r for r in rows if r is selected or
                   (selected.get("reference") and r.get("reference") == selected["reference"]) or
                   (selected.get("ticketId") and r.get("ticketId") == selected["ticketId"])]
        latest = related[0]
        booked = next((r for r in related if r["kind"] == "booking"), selected) if selected["kind"] != "escalation" else selected
        identity = booked.get("ticketId") or booked["reference"]
        words = [f"Your {booked['kind']} {identity} is {booked['status']}."]
        if booked.get("slot"):
            words.append("Scheduled for " + slot_time(booked["slot"]).strftime("%d %B at %I:%M %p") + " India time.")
        if booked.get("assignedSpecialist") or booked.get("queue"):
            words.append("Assigned to "+str(booked.get("assignedSpecialist") or booked["queue"])+".")
        if latest.get("latestUpdate"):
            words.append("Latest update: "+latest["latestUpdate"])
        response: Doc = {"externalId":identity, "found":True, "records":related[:4]}
        linked = next((row for row in related if row.get("zendeskTicketId")), None)
        if linked:
            try:
                async with httpx.AsyncClient(timeout=8) as client:
                    zd = await Zendesk(client).lookup(linked, email)
                words.append(f"Zendesk ticket ZD-{zd['zendeskTicketId']} is {zd['zendeskStatus']}.")
                response.update(zendeskTicketId=zd["zendeskTicketId"], zendeskStatus=zd["zendeskStatus"],
                                zendeskVerified=True, customerZendeskUrl=zd["customerUrl"])
            except ToolError:
                response["zendeskVerified"] = False
                words.append("The linked Zendesk ticket status could not be verified.")
        response["confirmation"] = " ".join(words)
        return response

    async def _reserve_slot(self, sid: str, slot: str) -> None:
        start = slot_time(slot)
        end = start + timedelta(hours=1)
        low, high = start.timestamp(), end.timestamp()
        key = fingerprint(os.getenv("GOOGLE_CALENDAR_ID", "dispatch"), "calendar")[:24]
        def reserve(doc: Doc) -> None:
            future = [b for b in doc.get("visits", []) if b["end"] > time.time()]
            if any(b["sessionId"] != sid and b["start"] < high and b["end"] > low for b in future):
                raise ToolError("This appointment overlaps another specialist visit. Choose a different time.")
            if not any(b["sessionId"] == sid for b in future):
                future.append({"sessionId":sid,"start":low,"end":high})
            if len(future) > 2000:
                raise ToolError("The dispatch schedule is full.")
            doc["visits"] = future
        await self.store.resource("vylkor_dispatch_slots",key,reserve)

    async def _booking_policy(self, sid: str, appliance: str) -> Doc | None:
        if os.getenv("GOOGLE_DRIVE_SOP_FOLDER_ID"):
            async with httpx.AsyncClient(timeout=12,follow_redirects=False) as client:
                return await booking_policy(LiveTools(client,sid).gateway,appliance)
        return None

    async def _book(self, sid: str, args: Doc, mode: str) -> Doc:
        state = await self.store.get(sid)
        offer = state.get("_visitOffer") or {}
        offered = offer.get("arguments") or {}
        turns = [t for t in state["transcript"] if t["speaker"] == "caller"]
        if (not offer or any(offered.get(k) != args[k] for k in ("appliance","slot"))
                or len(turns) <= offer["callerCount"] or not confirmed(turns[-1]["text"])):
            raise ToolError("Confirm the saved service address, phone and appointment time, then wait for the customer's agreement.")
        owner = state.get("customerUid")
        if not owner or self.store.name != "firestore":
            raise ToolError("Signed-in customer and Firestore booking storage are required.")
        current_profile = await read_user_resource(self.store,"users",owner)
        if (current_profile.get("uid") != owner or
            fingerprint(sid,"contact",current_profile) != offer.get("profileVersion")):
            raise ToolError("Your saved profile changed. Please confirm a fresh visit offer before scheduling.")
        async def step(name: str, inputs: Doc, policy: Doc | None = None) -> Doc:
            try:
                return await self.invoke(sid, name, inputs, _within_booking=True, _policy=policy)
            except DeskError as exc:
                return {"name":name, "success":False, "status":"error", "timestamp":now(), "error":str(exc)}
        started = time.monotonic()
        await self._reserve_slot(sid,args["slot"])
        issue = offered.get("issue") or next((t["text"] for t in turns if t["text"].strip().casefold() not in {"hi", "hello"}), "Technical specialist visit requested.")
        ticket = await step("create_ticket", {"appliance":args["appliance"], "issue":issue[:500]})
        parts: list[Doc] = [ticket]
        booking: Doc = {}
        if ticket.get("success"):
            tid = ticket["ticketId"]
            details = {"ticketId":tid, "slot":args["slot"]}
            # Check the appliance procedure while Calendar reserves and verifies the agreed time.
            booked, source = await asyncio.gather(step("book_dispatch",details),
                self._booking_policy(sid,args["appliance"]),return_exceptions=True)
            if isinstance(booked,BaseException):
                raise booked
            booking = booked
            parts.append(booking)
            if booking.get("success"):
                ref = public_ref(sid)
                summary = "Specialist visit scheduled."
                await self.store.record_booking({"customerUid":owner, "sessionId":sid, "reference":ref,
                    "ticketId":tid, "appliance":args["appliance"], "slot":booking["slot"], "status":"scheduled",
                    "eventId":booking["eventId"], "queue":"Technical Specialist Dispatch", "latestUpdate":summary, "updatedAt":now()})
                async def document_and_zendesk() -> list[Doc]:
                    if isinstance(source,BaseException):
                        # A failed source read is safe to retry within document creation.
                        selected = None
                    else:
                        selected = source
                    document = await step("create_service_document", {**details,"appliance":args["appliance"],"summary":summary},selected)
                    results = [document]
                    if document["success"] and zendesk_enabled():
                        results.append(await step("sync_zendesk_booking", details))
                    return results
                ledger, mirror, paperwork = await asyncio.gather(
                    step("append_ledger", {**details,"appliance":args["appliance"],"customer":"Service caller"}),
                    step("publish_visit_reference", details), document_and_zendesk())
                parts.extend([ledger, mirror, *paperwork])
                if paperwork[0]["success"]:
                    # Both recipients need verified links; an unavailable integration is identified in the mail.
                    parts.extend(await asyncio.gather(step("send_receipt",details),step("send_dispatch",details)))
        elapsed = round((time.monotonic()-started)*1000)
        await self.store.update(sid, lambda current: current.update(workspaceToolMs=elapsed))
        outputs = [self._short(p) for p in parts]
        if not booking.get("success"):
            return {"name":"book_service_visit", "mode":mode, "success":False, "status":"error", "timestamp":now(),
                    "externalId":ticket.get("ticketId"), "proofUrl":None, "steps":outputs, "data":{"steps":outputs},
                    "confirmation":"An appointment has not been verified.", "error":parts[-1].get("error","Booking failed."), "workspaceToolMs":elapsed}
        by_name = {p["name"]:p for p in parts if p["success"]}
        complete = len(by_name) == (8 if zendesk_enabled() else 7)
        ledger = by_name.get("append_ledger",{})
        document = by_name.get("create_service_document",{})
        email = by_name.get("send_receipt",{})
        specialist = by_name.get("send_dispatch",{})
        mirror = by_name.get("publish_visit_reference",{})
        spoken = f"Your specialist visit is booked for {slot_time(args['slot']).strftime('%d %B at %I:%M %p')} India time."
        spoken += " Your confirmation and dispatch emails were accepted." if email and specialist else " Some booking details still need verification."
        if not mirror:
            spoken += " The public calendar link is pending."
        raw = {"externalId":booking["eventId"], "eventId":booking["eventId"], "ticketId":ticket["ticketId"], "slot":booking["slot"],
               "reference":public_ref(sid), "url":ledger.get("proofUrl") or booking.get("proofUrl"), "proofAccess":"public" if ledger.get("proofUrl") else "owner",
               "steps":outputs,"confirmation":spoken,"bookingVerified":True,"rowNumber":ledger.get("rowNumber"),"messageId":email.get("messageId"),
               "publicCalendarEventId":mirror.get("eventId"),"publicCalendarUrl":mirror.get("url"),
               "dispatchMessageId":specialist.get("messageId"),"documentId":document.get("documentId"),"policySource":document.get("policySource"),
               "workspaceToolMs":elapsed}
        if zd := by_name.get("sync_zendesk_booking"):
            raw.update(zendeskTicketId=zd["zendeskTicketId"], customerZendeskUrl=zd["customerUrl"])
        result = normalized("book_service_visit",raw,mode,"Google Workspace")
        if not complete:
            result.update(success=False,status="partial",error="Calendar booked. One or more dependent steps require review.")
        return result

    async def _run_provider(self, sid: str, name: str, args: Doc, doc: Doc) -> Doc:
        if not is_connected(doc):
            raise ToolError("Live providers are unavailable.")
        if name == "book_service_visit":
            return await self._book(sid,args,"live")
        if name == "get_ticket_status":
            raw = await self._ticket_status(args,doc)
        elif name == "diagnose_or_reset_appliance":
            raw = await diagnose_or_reset(self.store, doc, args, sid)
        elif name == "record_first_contact_fix":
            raw = await self._record_resolution(sid,args,doc)
        elif name == "prepare_service_visit":
            raw = await self._prepare_visit(sid,args,doc)
        elif name == "sync_zendesk_booking":
            async with httpx.AsyncClient(timeout=12) as client:
                raw = await Zendesk(client).booking(doc, args)
            def link(ticket: Doc) -> None:
                if ticket.get("customerUid") != doc.get("customerUid") or ticket.get("sessionId") != sid:
                    raise ToolError("Cannot bind a Zendesk ticket outside this customer session.")
                for field in ("zendeskTicketId", "zendeskTenant", "zendeskExternalId"):
                    ticket[field] = raw[field]
            await self.store.resource("tickets", args["ticketId"], link)
        elif name in {"create_ticket","update_ticket"}:
            raw = await durable_resource(self.store,name,args,sid,doc.get("customerUid",""))
        else:
            if name == "generate_slides":
                args = {**args,"metrics":await self.metrics("live",fresh=True)}
            raw = await ToolHub(context=doc).execute(name,args,sid)
        if name == "generate_slides":
            raw["metrics"] = args["metrics"]
        return normalized(name,raw,"live",TOOLS[name]["provider"])

    async def invoke(self, sid: str, name: str, args: Doc, call_id: str | None = None, *, _within_booking: bool = False, _policy: Doc | None = None) -> Doc:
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
        if name in {"book_dispatch", "publish_visit_reference", "create_service_document", "append_ledger", "send_receipt", "send_dispatch", "sync_zendesk_booking"} and not _within_booking:
            raise DeskError("This action runs inside a customer-confirmed specialist booking.",422)
        if name == "book_service_visit":
            current = await self.store.get(sid)
            offer = current.get("_visitOffer") or {}
            if offer and not any(a["tool"] == name for a in current["actions"]):
                fresh = await read_user_resource(self.store, "users", current["customerUid"])
                if fingerprint(sid, "contact", fresh) != offer.get("profileVersion"):
                    raise DeskError("Your service profile changed. Please confirm the updated address, phone and visit time.",422)
        if name == "escalate_to_supervisor":
            return self._handoff_result(await self.escalate(sid, args.get("reason", "MANUAL_REQUEST"), args.get("callback", False),
                                                            call_id=call_id, model_args=args))
        aid = uid()
        reads = {"check_appliance_sensors", "get_warranty", "search_sop", "get_ticket_status", "prepare_service_visit", "generate_slides"}
        if name == "diagnose_or_reset_appliance" and args["operation"] == "diagnose":
            reads.add(name)
        once = {"book_service_visit", "create_ticket", "book_dispatch", "publish_visit_reference", "append_ledger", "create_service_document", "send_receipt", "send_dispatch", "sync_zendesk_booking"}
        semantic = {} if name in once else args
        key = fingerprint(sid, name, semantic) if name not in reads else fingerprint(sid, name, {"observation": call_id or aid})
        def reserve(doc: Doc) -> None:
            allow_agent(doc)
            bind_call(doc, call_id, name, args)
            if name == "book_service_visit" and not any(a["tool"] == name for a in doc["actions"]):
                offer = doc.get("_visitOffer") or {}
                turns = [t for t in doc["transcript"] if t["speaker"]=="caller"]
                if (any((offer.get("arguments") or {}).get(k) != args[k] for k in ("slot","appliance")) or
                        len(turns)<=offer.get("callerCount",0) or not confirmed(turns[-1]["text"])):
                    raise DeskError("A confirmed visit offer and the customer's subsequent agreement are required.",422)
            if name not in {"get_warranty", "search_sop", "get_ticket_status", "prepare_service_visit"}:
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
            if doc["mode"] == "live" and "slot" in args and name in {"publish_visit_reference", "append_ledger", "send_receipt", "send_dispatch", "create_service_document"}:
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
            result = payload_for_export(await self._run_provider(sid,name,args,{**doc,"_bookingPolicy":_policy} if _policy else doc))
            status = TOOLS[name]["status"] if result["success"] else "Review needed"
        except Exception as exc:
            msg = safe_failure(exc, doc["mode"] == "live")
            result = {"name": name, "mode": doc["mode"], "success": False, "status": "error", "timestamp": now(), "data": {},
                      "externalId": None, "proofUrl": None, "error": msg,
                      "confirmation": msg if name == "diagnose_or_reset_appliance" else "The action could not be verified."}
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

    async def slides(self, sid: str) -> Doc:
        doc = await self.store.get(sid)
        deck = next((a["payload"]["result"] for a in reversed(doc["actions"])
                     if a["tool"] == "generate_slides" and a.get("success")), None)
        return dict(deck) if deck else slides_from_metrics(await self.metrics("live", fresh=True))
