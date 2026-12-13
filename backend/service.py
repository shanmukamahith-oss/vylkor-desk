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
from vylkor_mcp.common import IST, SlotUnavailable, fingerprint, public_ref, slides_from_metrics, slot_time
from datetime import datetime, timedelta
from vylkor_mcp.live import LiveTools
from vylkor_mcp.http import required_id
from vylkor_mcp.mail import action_proofs, send_complaint_mail
from vylkor_mcp.schema import COMPLAINT_STEPS
from vylkor_mcp.search import booking_policy
from vylkor_mcp.routing import dispatch
from vylkor_mcp.zendesk import Zendesk, ZendeskAccessUnavailable, firestore_ticket, enabled as zendesk_enabled

from .operations import CHANNELS, ROUTES, active_priority_followup, attach_escalation, durable_resource, handoff_phrase, is_connected, normalized, safe_failure

from .call_menu import OFFER, OPTIONS, TARGETS, selected_option
from .call_outcomes import final_case, final_email_due, public_outcome, upsert_service_ticket, verified_profile
from .customer_auth import read as read_user_resource
from .devices import diagnose_or_reset
from .fcr_receipts import enqueue as enqueue_receipt, ensure_queued
from .guardrails import evaluate, priority_declined, priority_kind
from .field_data import settings as field_settings
from .storage import Doc, Store, now
from vylkor_mcp.appointment_time import dated_text
from . import iot_voice, visit_slots
from .text_intent import AVAILABLE, BOOK_WORD, VISIT_REFUSAL, VISIT_TOPIC, appliance_in, booking_clause, callback_requested, held_selection
from .text_intent import APPLIANCES, CANCEL, INDIC_VISIT, NO_ACTION, VISIT, complaint_authorized, confirmed, intent, resolved_text, visit_slot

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


def caller_input(doc: Doc, text: str, turn_id: str | None = None, *, final: bool = True) -> None:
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
    for kind, detail in evaluate(turns, doc.get("_refundThreshold", 5000)):
        if not final and kind != "safety":
            continue
        if all(r["kind"] != kind for r in doc["risks"]):
            doc["risks"].append(dict(kind=kind, detail=detail, time=now()))
    if any(r["kind"] in {"safety", "refund", "manual"} for r in doc["risks"]) and (doc["status"] != "supervisor" or active_priority_followup(doc)):
        callback = bool(re.search(r"call me back|call back|callback|ring me back", text, re.I))
        attach_escalation(doc, callback=callback)
        doc["summary"] = "Supervisor review requested. " + " ".join(r["detail"] for r in doc["risks"])


def allow_agent(doc: Doc, tool: str = "") -> None:
    if doc.get("agent_state") in {"MUTING_FOR_HUMAN", "INACTIVE_HUMAN_CONFERENCE"}:
        raise DeskError("A human operator has control of this call.")
    if (tool in {"get_available_visit_slots", "prepare_service_visit", "book_service_visit"} and
            doc["status"] in {"escalated", "supervisor"} and not doc.get("_phoneEnded") and not doc.get("_customerWorkflowEnded")
            and (active_priority_followup(doc) or (doc.get("escalation") or {}).get("status") == "waiting")):
        return
    if (active_priority_followup(doc) and tool in {"", "get_ticket_status", "search_knowledge", "get_warranty", "get_known_issues"}):
        return
    if (tool == "get_ticket_status" and doc["status"] == "escalated"
            and (doc.get("escalation") or {}).get("status") == "waiting" and not doc.get("_phoneEnded")):
        return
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

    async def create(self, dialect: str = "AUTO", live: bool = True, *, customer_profile: Doc | None = None, device_id: str | None = None) -> Doc:
        if not live:
            raise DeskError("Service requires live providers.", 422)
        profile = copy.deepcopy(customer_profile or {})
        owner = str(profile.get("uid", ""))
        recent = await self.store.read_customer_records(owner) if owner else []
        token = secrets.token_urlsafe(32)
        doc = new_call_document(uid(), dialect, profile, recent, self.store.name, token)
        if device_id:
            from .iot_gateway import get_device
            doc["_iotDevice"] = iot_voice.snapshot(await get_device(self.store, owner, device_id))
        doc["_refundThreshold"] = (await field_settings(self.store))["refundThreshold"]
        await self.store.create(doc)
        return {**await self.snapshot(doc), "accessToken": token}

    async def authorized_record(self, sid: str, token: str) -> Doc | None:
        if len(sid) != 32 or not all(c in "0123456789abcdef" for c in sid) or not token:
            return None
        try:
            doc = await self.store.get(sid)
        except KeyError:
            return None
        valid = hmac.compare_digest(doc["_token"], hashlib.sha256(token.encode()).hexdigest())
        return doc if valid else None

    async def authorize(self, sid: str, token: str) -> bool:
        return await self.authorized_record(sid, token) is not None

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
        specialist = doc.get("_specialistCase")
        return {**{k: v for k, v in doc.items() if not k.startswith("_") and k != "forwarding"},
                **({"specialistCase": specialist} if specialist else {}),
                "customerCallEnded": bool(doc.get("_customerWorkflowEnded")),
                "priorityContact": self.priority_receipt(doc), "revision": doc["_rev"], "metrics": await self.metrics(doc["mode"])}

    @staticmethod
    def priority_receipt(doc: Doc, target: str = "") -> Doc:
        case = doc.get("escalation") or {}
        selected = target or (doc.get("_priorityTarget") or (doc.get("priorityContact") or {}).get("target", ""))
        if selected == "specialist":
            case = doc.get("_specialistCase") or doc.get("specialistCase") or case
        if case.get("contactMode") != "priority_follow_up":
            return {}
        reason = case["reason"]
        return {"reference":case["reference"], "route":case["route"], "queue":case["route"],
                "target":"specialist" if reason == "TECHNICAL_SPECIALIST" else "supervisor",
                "priority":"urgent", "contactMode":"priority_follow_up",
                "routingStatus":case.get("routingStatus","pending"),
                "alertAccepted":bool(case.get("alertAccepted")), "customerAlertAccepted":bool(case.get("customerAlertAccepted")),
                "zendeskTicketId":case.get("zendeskTicketId"), "reason":reason}


    async def get(self, sid: str) -> Doc:
        doc = await self.store.get(sid)
        if doc.get("_urgentQueuePending"):
            from .urgent_receipts import recover_queued
            await recover_queued(self.store, doc)
        await self._queue_visit_paperwork(doc)
        return await self.snapshot(doc)

    async def change(self, sid: str, fn: Callable[[Doc], None], *, recount: bool = False) -> Doc:
        doc = await self.store.update(sid, fn)
        if recount:
            self._metric_cache.pop(doc["mode"], None)
        return await self.snapshot(doc)

    @staticmethod
    def _select(doc: Doc, option: str, appliance: str = "") -> None:
        if option == "continue":
            doc["handoffOffer"] = {"active": False, "reason": ""}
            return
        doc["serviceMenu"] = {"option": option, "label": OPTIONS[option], "appliance": appliance}
        if option not in TARGETS:
            return
        target = TARGETS[option]
        reason = "TECHNICAL_SPECIALIST" if target == "specialist" else "MANUAL_REQUEST"
        old = doc.get("escalation") or {}
        if target == "specialist" and old and old["reason"] != reason:
            # A customer can choose a specialist while a mandatory safety/billing supervisor stays assigned.
            if not doc.get("_specialistCase"):
                shell = {**doc, "risks": [], "escalation": None, "actions": []}
                separate = attach_escalation(shell, reason)
                separate.update(reference="ESC-" + fingerprint(doc["id"], "technical-handoff")[:12].upper(), independent=True)
                separate["id"] = separate["reference"]
                doc["_specialistCase"] = separate
            case = doc["_specialistCase"]
        else:
            case = attach_escalation(doc, reason)
        if target == "supervisor" and case["severity"] == "normal":
            case["severity"] = "high"
        if not verified_profile(doc) and doc.get("sourceChannel") == "google-cx" and re.fullmatch(r"\+[1-9]\d{7,14}", str(doc.get("_phoneCallback", ""))):
            case["callbackPhone"] = doc["_phoneCallback"]
        doc["_priorityTarget"] = target
        doc.pop("forwarding", None)
        if verified_profile(doc) and not any(r["name"] == "customer_email" and r["reason"] == case["reason"] for r in case["dispatches"]):
            case["routingStatus"] = "pending"
        doc["handoffOffer"] = {"active": False, "reason": ""}

    async def select_menu(self, sid: str, option: str | int, *, appliance: str = "", turn_id: str | None = None,
                          wait_dispatch: bool = True) -> Doc:
        number = str(option)
        if number not in OPTIONS or appliance and appliance.casefold() not in APPLIANCES:
            raise DeskError("Choose an available service menu option and appliance.", 422)
        appliance = APPLIANCES[appliance.casefold()] if appliance else ""
        def choose(doc: Doc) -> None:
            if doc["status"] in STOPPED and not active_priority_followup(doc):
                raise DeskError("This call is no longer accepting menu selections.")
            description = OPTIONS[number] + (" · " + appliance if appliance else "")
            if turn_id and any(t["id"] == turn_id and t["speaker"] == "caller" for t in doc["transcript"]):
                if any(t["id"] == turn_id and t["text"] != description for t in doc["transcript"]):
                    raise DeskError("This call selection was already used.")
                return
            if doc["status"] == "ready":
                doc["status"] = "active"
            line(doc, "caller", description, turn_id)
            self._select(doc, number, appliance)
        doc = await self.store.update(sid, choose)
        return await self._after_input(doc, wait_dispatch)

    async def request_forward(self, sid: str, target: str, *, turn_id: str | None = None, wait_dispatch: bool = True) -> Doc:
        if target == "continue":
            return await self.input_text(sid, "Continue with Vylkor Desk", turn_id, wait_dispatch=wait_dispatch)
        if target not in TARGETS.values():
            raise DeskError("Choose a technical specialist or supervisor.", 422)
        return await self.select_menu(sid, "5" if target == "specialist" else "6", turn_id=turn_id, wait_dispatch=wait_dispatch)

    async def reconcile_phone_pairing(self, sid: str) -> Doc:
        def link(doc: Doc) -> None:
            if doc.get("sourceChannel") != "google-cx":
                raise DeskError("A telephone session is required.", 403)
            if not verified_profile(doc):
                return
            for key in ("escalation", "_specialistCase"):
                case = doc.get(key) or {}
                if not case or case.get("customerUid") not in {"", doc["customerUid"]}:
                    continue
                if not case.get("customerUid"):
                    case.update(customerUid=doc["customerUid"], pairedAfterCreation=True, routingStatus="pending", updatedAt=now())
                    if case["severity"] == "normal":
                        case["severity"] = "high"
                if case.get("pairedAfterCreation"):
                    for item in case["dispatches"]:
                        if item["name"] == "pairing" and item.get("success") and not item.get("data", {}).get("routingVerified"):
                            item["name"] = "pairing_before_group_readback"
                            case["routingStatus"] = "pending"
                        # A requester-validation failure preceded any Gmail write. Other outcomes must be reconciled.
                        if (item["name"] == "customer_email" and item.get("error") ==
                                "The current Zendesk requester does not match this customer."):
                            item["name"] = "customer_email_before_pairing"
                            case["routingStatus"] = "pending"
        doc = await self.store.update(sid, link)
        return await self._after_input(doc, True)

    async def note_transfer(self, sid: str, target: str, status: str, *, wait_dispatch: bool = True) -> Doc:
        if status not in {"transfer_requested", "callback_requested"}:
            raise DeskError("Unknown telephone transfer outcome.", 422)
        def observed(doc: Doc) -> None:
            record = doc.get("forwarding") or {}
            if target not in TARGETS.values() or record.get("target") != target or doc.get("sourceChannel") != "google-cx":
                raise DeskError("No matching telephone transfer was requested.")
            record["status"] = status
            case = doc.get("_specialistCase") if target == "specialist" and doc.get("_specialistCase") else doc.get("escalation")
            if case and status == "callback_requested":
                case.update(callbackRequested=True, updatedAt=now())
        doc = await self.store.update(sid, observed)
        case_key = "_specialistCase" if target == "specialist" and doc.get("_specialistCase") else "escalation"
        if status == "callback_requested":
            job = self._schedule_dispatch(sid, case_key)
            if wait_dispatch:
                return await asyncio.shield(job)
        return await self.snapshot(doc)

    async def input_text(self, sid: str, text: str, turn_id: str | None = None, *, wait_dispatch: bool = True, final: bool = True) -> Doc:
        def record(doc: Doc) -> None:
            offered = bool((doc.get("handoffOffer") or {}).get("active"))
            choice = selected_option(text, offered=offered) if final else ""
            prior_risks = {r["kind"] for r in doc["risks"]}
            caller_input(doc, text[:2400], turn_id, final=final)
            if doc["status"] == "supervisor" and not active_priority_followup(doc):
                return
            if choice:
                self._select(doc, choice)
            elif new_risk := next((r["kind"] for r in doc["risks"] if r["kind"] not in prior_risks), ""):
                doc["_priorityTarget"] = "supervisor"
                doc["handoffOffer"] = {"active": False, "reason": new_risk}
            elif final and priority_declined(text):
                doc["handoffOffer"] = {"active": False, "reason": "declined"}
            elif final and OFFER.search(text):
                doc["handoffOffer"] = {"active": True, "reason": "unresolved"}
        doc = await self.store.update(sid, record)
        return await self._after_input(doc, wait_dispatch)

    async def _after_input(self, doc: Doc, wait: bool) -> Doc:
        jobs = [self._schedule_dispatch(doc["id"], key) for key in ("escalation", "_specialistCase")
                if (doc.get(key) or {}).get("routingStatus") == "pending"]
        if jobs and wait:
            await asyncio.gather(*(asyncio.shield(job) for job in jobs))
            return await self.get(doc["id"])
        return await self.snapshot(doc)

    async def inbox(self, limit: int = 50, *, technical: bool = False) -> list[Doc]:
        return await self.store.inbox(max(1, min(100, limit)), technical=technical)

    async def escalation_by_reference(self, ref: str) -> Doc:
        if not re.fullmatch(r"ESC-[0-9A-F]{12}", ref):
            raise KeyError(ref)
        return await self.store.escalation_by_reference(ref)

    async def listen(self, sid: str) -> AsyncGenerator[Doc, None]:
        async with aclosing(self.store.listen(sid)) as stream:
            async for doc in stream:
                yield await self.snapshot(doc)

    async def watch_inbox(self, limit: int = 50, *, technical: bool = False) -> AsyncGenerator[list[Doc], None]:
        async with aclosing(self.store.watch_inbox(max(1, min(100, limit)), technical=technical)) as stream:
            async for rows in stream:
                yield rows

    @staticmethod
    def case_context(doc: Doc, *, reason: str = "", ref: str = "") -> Doc:
        """Project one authorized case for a staff operation or a detail stream."""
        for name in ("escalation", "_specialistCase", "specialistCase"):
            case = doc.get(name) or {}
            if not case or (reason and case["reason"] != reason) or (ref and case["reference"] != ref):
                continue
            result = {k:v for k,v in doc.items() if k not in {"specialistCase", "_specialistCase", "priorityContact"}}
            result["escalation"] = case
            if name != "escalation" or case.get("independent"):
                result["status"] = {"accepted": "supervisor", "resolved": "resolved"}.get(case["status"], "escalated")
            return result
        raise DeskError("This case was rerouted. Refresh the inbox.", 409)

    async def supervisor_text(self, sid: str, text: str, *, case_reason: str = "", request_id: str | None = None) -> Doc:
        from .staff_updates import case_update
        doc = self.case_context(await self.store.get(sid), reason=case_reason)
        if doc["escalation"]["status"] != "accepted":
            raise DeskError("Accept this case before sending a reply.")
        if not text.strip():
            raise DeskError("Enter a customer message.", 422)
        event = request_id or hashlib.sha256(text.encode()).hexdigest()
        await case_update(self.store, doc, "In review", text, "reply-" + event)
        return self.case_context(await self.get(sid), reason=case_reason)

    async def resolve(self, sid: str, *, case_reason: str = "") -> Doc:
        def close(doc: Doc) -> None:
            selected = self.case_context(doc, reason=case_reason)["escalation"]
            if selected.get("independent"):
                if selected["status"] not in {"accepted", "resolved"}:
                    raise DeskError("Accept this case before resolving it.")
                selected.update(status="resolved", updatedAt=now())
                return
            if doc["status"] == "resolved":
                return
            if doc["status"] != "supervisor":
                raise DeskError("Accept this case before resolving it.")
            doc["status"] = "resolved"
            if doc.get("escalation"):
                doc["escalation"].update(status="resolved", updatedAt=now())
            doc["summary"] = "The service team resolved this case."
            line(doc, "system", doc["summary"])
        await self.change(sid, close, recount=True)
        from .callbacks import complete_for_session
        from .field_jobs import handoff_confirmation
        doc = self.case_context(await self.store.get(sid), reason=case_reason)
        if doc["escalation"].get("independent"):
            from .staff_updates import case_update
            await case_update(self.store, doc, "Resolved", "Your technical specialist resolved this case.", "resolved")
            return self.case_context(await self.get(sid), reason=case_reason)
        await complete_for_session(self.store, doc)
        if verified_profile(doc):
            await handoff_confirmation(self, doc)
            return await self.get(sid)
        return await self._final_confirmation(sid)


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

    async def start_voice(self, sid: str, token: str = "", *, transport: str = "", client_key: str = "") -> bool:
        return await self.claim_voice(sid, token, transport=transport, client_key=client_key) is not None

    async def claim_voice(self, sid: str, token: str = "", *, transport: str = "", client_key: str = "") -> Doc | None:
        """Return the current admission, provider context and deadline under the winning lease."""
        claim = transport or uid()
        def begin(doc: Doc) -> None:
            same_browser = bool(client_key and doc.get("_voiceClient") == client_key)
            if doc.get("_customerWorkflowEnded") or doc["mode"] != "live" or (doc.get("_voiceClaim") and not same_browser
                    and doc.get("_voiceLeaseUntil", float("inf")) > time.time()):
                return
            if token and not hmac.compare_digest(doc["_token"], hashlib.sha256(token.encode()).hexdigest()):
                return
            if token and active_priority_followup(doc):
                doc.update(_voiceClaim=claim)
                doc["escalation"].update(callerConnected=True, updatedAt=now())
            elif doc["status"] in {"ready", "active"}:
                doc.update(status="active", _voiceClaim=claim)
            elif (token and doc["status"] == "escalated" and (case := doc.get("escalation") or {}).get("status") == "waiting"
                    and (case.get("callerConnected") or doc.get("_rejoinUntil", 0) >= time.time())):
                doc.pop("_rejoinUntil", None)
                doc["_voiceClaim"] = claim
                case.update(callerConnected=True, updatedAt=now())
            if transport and doc.get("_voiceClaim") == claim:
                doc.update(_voiceLeaseUntil=time.time() + 60, _voiceClient=client_key)
        result = await self.store.update(sid, begin)
        self._metric_cache.pop("live", None)
        return result if result.get("_voiceClaim") == claim else None

    async def release_voice_transport(self, sid: str, transport: str, admitted: bool) -> None:
        def release(doc: Doc) -> None:
            if doc.get("_voiceClaim") != transport:
                return
            doc.pop("_voiceClaim", None)
            doc.pop("_voiceLeaseUntil", None)
            if doc["status"] == "active" and not admitted:
                doc["status"] = "ready"
            if doc["status"] in {"escalated", "supervisor"} and doc.get("escalation"):
                doc["escalation"].update(callerConnected=False, updatedAt=now())
                doc["_rejoinUntil"] = time.time() + 300
        await self.store.update(sid, release)

    async def message(self, sid: str, text: str) -> Doc:
        doc = await self.input_text(sid, text)
        current = await self.store.get(sid)
        if current.get("_voiceClaim") or current["status"] in {"completed", "resolved"}:
            return doc
        name, args, reply, pending = intent(current, text)
        if current["status"] in STOPPED and name not in {"get_available_visit_slots", "book_service_visit", "prepare_service_visit"}:
            return doc
        if name:
            try:
                if name == "book_service_visit":
                    turn = next(r for r in reversed(current["transcript"]) if r["speaker"] == "caller")
                    result = await self.book_requested_visit(sid, args, turn["id"], text)
                else:
                    result = await self.invoke(sid, name, args)
                reply = str(result.get("confirmation") or "The action could not be verified.")
            except DeskError as exc:
                reply = str(exc)
        def answer(state: Doc) -> None:
            if state["status"] in {"completed", "resolved"} or state.get("_voiceClaim") or state.get("agent_state") in {"MUTING_FOR_HUMAN", "INACTIVE_HUMAN_CONFERENCE"}:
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

    async def end_voice(self, sid: str, token: str = "", *, transport: str = "", queued_phone_close: bool = False) -> Doc:
        def done(doc: Doc) -> None:
            if transport and doc.get("_voiceClaim") != transport:
                return
            if token and not hmac.compare_digest(doc["_token"], hashlib.sha256(token.encode()).hexdigest()):
                return
            doc["_customerWorkflowEnded"] = True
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
            doc.pop("_voiceLeaseUntil", None)
        ended = await self.store.update(sid, done)
        self._metric_cache.pop(ended["mode"], None)
        if (transport and ended.get("_voiceClaim")) or (token and not hmac.compare_digest(ended["_token"], hashlib.sha256(token.encode()).hexdigest())):
            return await self.snapshot(ended)
        if ended["status"] in {"completed","resolved"}:
            from .callbacks import complete_for_session
            await complete_for_session(self.store, ended)
        if queued_phone_close and ended.get("sourceChannel") == "google-cx":
            return await self.snapshot(ended)
        return await self._final_confirmation(sid)

    async def flush_phone_handoff(self, sid: str, *, closing: bool = False) -> None:
        doc = await self.store.get(sid)
        if doc.get("sourceChannel") != "google-cx":
            raise DeskError("Unknown telephone handoff.", 404)
        if closing and not doc.get("_phoneEnded"):
            raise DeskError("Telephone session is still closing.", 503)
        for key in ("escalation", "_specialistCase"):
            if doc.get(key):
                await asyncio.shield(self._schedule_dispatch(sid, key))
        if closing:
            await self._final_confirmation(sid)
        current = await self.store.get(sid)
        if any((current.get(key) or {}).get("routingStatus") == "pending" for key in ("escalation", "_specialistCase")):
            raise DeskError("Telephone dispatch is in progress.", 503)

    async def _final_confirmation(self, sid: str) -> Doc:
        def reserve(doc: Doc) -> None:
            if (not verified_profile(doc) or not is_connected(doc) or self.store.name != "firestore"
                    or not zendesk_enabled() or not any(t["speaker"] == "caller" for t in doc["transcript"])):
                return
            if doc.get("escalation"):
                for key in ("escalation", "_specialistCase"):
                    case = doc.get(key) or {}
                    if case and final_email_due(doc, case) and not any(
                            r["name"] == "customer_email" and r["reason"] == case["reason"] for r in case["dispatches"]):
                        case["routingStatus"] = "pending"
                return
            if doc.get("_closingCase"):
                return
            receipts = action_proofs(doc)
            previous = receipts.get("send_receipt") or (receipts.get("send_complaint_receipt") if not doc.get("_fixed") else None)
            if previous:
                doc["finalConfirmation"] = {"status": "accepted", "messageId": previous.get("messageId"),
                                            "reference": previous.get("ticketId"), "workflow": "service-receipt"}
                return
            # A Calendar or Gmail write with an uncertain outcome must be reconciled on the
            # original workflow. Never send another confirmation or open a parallel ticket.
            if any(a["tool"] in {"book_dispatch", "send_receipt", "send_complaint_receipt"} for a in doc["actions"]) and not doc.get("_fixed"):
                doc["finalConfirmation"] = {"status": "review_needed", "workflow": "service-receipt"}
                return
            doc["_closingCase"] = final_case(doc)
        doc = await self.store.update(sid, reserve)
        await ensure_queued(self.store, doc)
        await self._queue_visit_paperwork(doc)
        if (doc.get("_closingCase") or {}).get("routingStatus") == "pending":
            return await asyncio.shield(self._schedule_dispatch(sid, "_closingCase"))
        return await self._after_input(doc, True)

    async def takeover(self, sid: str, *, case_reason: str = "") -> Doc:
        def take(doc: Doc) -> None:
            if case_reason:
                case = self.case_context(doc, reason=case_reason)["escalation"]
                if case.get("independent"):
                    if case["status"] == "resolved":
                        raise DeskError("This case was already resolved.")
                    case.update(status="accepted", updatedAt=now())
                    return
            if doc["status"] == "supervisor":
                return
            if doc["status"] not in {"escalated", "active"}:
                raise DeskError("Begin a call before taking it over.")
            doc["status"] = "supervisor"
            if doc.get("escalation"):
                doc["escalation"].update(status="accepted", updatedAt=now())
            latest = next((t["text"] for t in reversed(doc["transcript"]) if t["speaker"] == "caller"), "")
            risks = " ".join(r["detail"] for r in doc["risks"])
            doc["summary"] = f"Staff accepted the case for email follow-up. Last caller request: {latest} {risks}".strip()
        result = await self.change(sid, take)
        return self.case_context(result, reason=case_reason) if case_reason else result

    def _schedule_dispatch(self, sid: str, case_key: str = "escalation") -> asyncio.Task[Doc]:
        key = sid + "/" + case_key
        task = self._dispatch_tasks.get(key)
        if task is None or task.done():
            task = asyncio.create_task(self._dispatch_routes(sid, case_key))
            self._dispatch_tasks[key] = task
            def discard(done: asyncio.Task[Doc]) -> None:
                if self._dispatch_tasks.get(key) is done:
                    self._dispatch_tasks.pop(key, None)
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
                turns = [row["text"] for row in doc["transcript"] if row["speaker"] == "caller"]
                kind = priority_kind(turns, doc.get("_refundThreshold", 5000))
                permitted = {"safety": "SAFETY_HAZARD", "refund": "HIGH_VALUE_REFUND",
                             "specialist": "TECHNICAL_SPECIALIST", "manual": "MANUAL_REQUEST"}
                if permitted.get(kind) != reason:
                    raise DeskError("This caller turn did not request staff follow-up or meet the safety or refund threshold.", 422)
            attach_escalation(doc, reason, callback)
        await self.store.update(sid, enter)
        return await asyncio.shield(self._schedule_dispatch(sid))

    async def _notify(self, channel: str, doc: Doc) -> Doc:
        case = doc["escalation"]
        if not is_connected(doc) or self.store.name != "firestore":
            raise ToolError("Live escalation routing requires Firestore and enabled connectors.")
        if channel == "customer_email" and doc.get("sourceChannel") == "iot":
            from .iot_alerts import send_alert_mail
            iot_binding: Doc = next((r["data"] for r in case["dispatches"] if r["name"] == "zendesk" and r.get("success")), {})
            return await send_alert_mail(self.store, doc["_iotAlertId"], {**iot_binding, "priority": "urgent"})
        if channel == "ticket":
            return await upsert_service_ticket(self.store, doc, case)
        async with httpx.AsyncClient(timeout=12, follow_redirects=False) as client:
            live = LiveTools(client, doc["id"], doc)
            if channel == "pairing":
                binding = next((r.get("data") or {} for r in reversed(case["dispatches"]) if r["name"] == "zendesk" and r.get("success")), {})
                if not binding:
                    raise ToolError("Zendesk requester binding awaits a verified handoff ticket.")
                await upsert_service_ticket(self.store, doc, case)
                if binding.get("ticketingMode") == "FIRESTORE NATIVE":
                    return firestore_ticket(binding["ticketId"])
                try:
                    return await Zendesk(client).bind_phone_customer(binding, case, doc)
                except ZendeskAccessUnavailable:
                    return firestore_ticket((await upsert_service_ticket(self.store, doc, case))["ticketId"])
            if channel == "document":
                return await live.create_service_document({}, service_outcome=public_outcome(case))
            if channel == "zendesk" and not zendesk_enabled():
                ticket = await upsert_service_ticket(self.store, doc, case)
                return firestore_ticket(ticket["ticketId"])
            try:
                return await dispatch(live, channel, case, doc)
            except ZendeskAccessUnavailable:
                if channel != "zendesk":
                    raise
                ticket = await upsert_service_ticket(self.store, doc, case)
                return firestore_ticket(ticket["ticketId"])

    async def _dispatch_routes(self, sid: str, case_key: str = "escalation") -> Doc:
        doc = await self.store.get(sid)
        case = doc[case_key]
        route_reason = case["reason"]
        closing = route_reason == "SERVICE_COMPLETE"
        urgent = case.get("contactMode") == "priority_follow_up"
        channels = ["ledger", "ticket", "document"]
        if case.get("callbackRequested"):
            channels.append("calendar")
        identified = verified_profile(doc) and (urgent or zendesk_enabled())
        confirm_customer = identified and final_email_due(doc, case)
        async def send(channel: str) -> None:
            attempt = uid()
            def reserve(current: Doc) -> None:
                record = current[case_key]
                if record["reason"] != route_reason or any(r["name"] == channel and r.get("reason") == route_reason for r in record["dispatches"]):
                    return
                if channel == "zendesk" and any(r["name"] == "zendesk" and r["status"] == "running"
                                                 for r in record["dispatches"]):
                    # The original sender will dispatch the upgraded route after its ticket readback.
                    return
                if channel == "customer_email" and not any(
                    r["name"] == "zendesk" and r["reason"] == route_reason and r["status"] != "running"
                    for r in record["dispatches"]
                ):
                    # A concurrent dispatcher still owns the ticket readback for this reason.
                    return
                required = {"document", "ticket", "ledger"} if channel in {"zendesk", "customer_email"} else set()
                if channel == "customer_email" and record.get("pairedAfterCreation"):
                    required.add("pairing")
                if channel in {"pairing", "customer_email"} or urgent and channel == "gmail":
                    required.add("zendesk")
                for dependency in required:
                    receipt: Doc = next((r for r in record["dispatches"] if r["name"] == dependency and r.get("reason") == route_reason), {})
                    if not receipt or receipt.get("status") == "running":
                        return
                if channel == "customer_email":
                    if not final_email_due(current, record):
                        return
                    if not urgent:
                        current["_finalMailClaim"] = record["reference"] + "/" + route_reason
                stamp = now()
                record["dispatches"].append({"id": attempt, "name": channel, "reason": route_reason,
                    "provider": CHANNELS[channel], "status": "running", "success": False,
                    "timestamp": stamp, "mode": current["mode"], "externalId": None, "proofUrl": None, "data": {}})
                record["updatedAt"] = stamp
            claimed = await self.store.update(sid, reserve)
            if not any(r["id"] == attempt for r in claimed[case_key]["dispatches"]):
                return
            try:
                raw = await self._notify(channel, {**claimed, "escalation": claimed[case_key]})
                if channel == "zendesk" and raw.get("zendeskTicketId"):
                    ticket = next((r.get("data", {}).get("ticketId") for r in claimed[case_key]["dispatches"] if r["name"] == "ticket" and r.get("success")), "")
                    if ticket:
                        def link(row: Doc) -> None:
                            if row.get("sessionId") != sid or row.get("customerUid") != claimed.get("customerUid"):
                                raise ToolError("The Zendesk binding requires ownership review.")
                            row.update({k: raw[k] for k in ("zendeskTicketId", "zendeskExternalId", "zendeskTenant")})
                        await self.store.resource("tickets", ticket, link)
                result = normalized(channel, raw, claimed["mode"], CHANNELS[channel])
                if channel == "zendesk" and not raw.get("routingVerified") and raw.get("ticketingMode") != "FIRESTORE NATIVE":
                    result.update(status="partial", success=False,
                                  error=f"Verify the Zendesk priority, tags and assignment to {case['route']}.")
            except Exception as exc:
                result = {"name": channel, "status": "review_needed", "success": False, "provider": CHANNELS[channel],
                          "externalId": None, "proofUrl": None, "timestamp": now(), "data": {},
                          "error": safe_failure(exc, doc["mode"] == "live")}
            def finish(current: Doc) -> None:
                record = current[case_key]
                item = next(r for r in record["dispatches"] if r["id"] == attempt)
                item.update(result)
                if channel == "zendesk" and result.get("zendeskTicketId"):
                    for field in ("zendeskTicketId", "zendeskTenant", "zendeskExternalId"):
                        record[field] = result[field]
                if channel == "customer_email" and record["reason"] == route_reason:
                    record["customerAlertAccepted"] = bool(result.get("messageId") and result.get("success"))
                    current["finalConfirmation"] = {"status": "accepted" if result.get("success") else "review_needed",
                        "messageId": result.get("messageId"), "reference": record["reference"], "workflow": route_reason}
                record["updatedAt"] = now()
            await self.store.update(sid, finish)
        await asyncio.gather(*(send(channel) for channel in channels))
        if zendesk_enabled() or urgent:
            channels.append("zendesk")
            await send("zendesk")
        if identified and case.get("pairedAfterCreation"):
            channels.append("pairing")
            await send("pairing")
        emails = (["gmail"] if not closing else []) + (["customer_email"] if confirm_customer else [])
        channels.extend(emails)
        await asyncio.gather(*(send(name) for name in emails))
        def settle(current: Doc) -> None:
            record = current[case_key]
            if record["reason"] != route_reason:
                return
            expected = set(channels)
            if not urgent and not final_email_due(current, record):
                expected.discard("customer_email")
            current_routes = [r for r in record["dispatches"] if r["reason"] == route_reason and r["name"] in expected]
            if any(r["status"] == "running" for r in current_routes) or {r["name"] for r in current_routes} != expected:
                return
            record["routingStatus"] = "verified" if all(r["success"] for r in current_routes) else "partial"
            accepted = any(r["name"] == "gmail" and r["success"] for r in current_routes)
            if closing:
                return
            record["alertAccepted"] = accepted
            record["confirmation"] = handoff_phrase(current, record, accepted)
            if current["status"] == "escalated" and case_key == "escalation":
                current["summary"] = record["confirmation"]
            if current["mode"] == "live":
                key = "escalation/" + record["reason"]
                action = next((a for a in current["actions"] if a.get("requestKey") == key), None)
                if action is None:
                    action = self.action(uid(), "escalate_to_supervisor", {"reason": route_reason}, "live", key)
                    current["actions"].append(action)
                receipt = self._handoff_result({**current, "escalation": record})
                self._finish_action(action, receipt, "Escalated" if receipt["success"] else "Review needed")
        settled = await self.store.update(sid, settle)
        if urgent and verified_profile(settled):
            from .urgent_receipts import queue_receipt
            current_case = settled[case_key]
            for item in current_case["dispatches"]:
                if item["name"] == "customer_email" and item.get("success") and item["reason"] == route_reason:
                    await queue_receipt(self.store, settled, current_case, item["data"])
        if identified and not confirm_customer and final_email_due(settled, settled[case_key]):
            return await self._dispatch_routes(sid, case_key)
        if (settled[case_key].get("pairedAfterCreation") and "pairing" not in channels and zendesk_enabled() and verified_profile(settled)):
            return await self._dispatch_routes(sid, case_key)
        if settled[case_key]["reason"] != route_reason or (
                settled[case_key].get("callbackRequested") and "calendar" not in channels):
            return await self._dispatch_routes(sid, case_key)
        return await self.snapshot(settled)

    def _handoff_result(self, doc: Doc) -> Doc:
        case = doc["escalation"]
        proof = next((r.get("proofUrl") for r in case["dispatches"] if r["name"] == "ledger" and r["success"]), None)
        raw = {"externalId": case["reference"], "reference": case["reference"], "route": case["route"], "reason": case["reason"],
               "customerAlertAccepted":bool(case.get("customerAlertAccepted")), "priority":case.get("priority"),
               "contactMode":case.get("contactMode"), "zendeskTicketId":case.get("zendeskTicketId"),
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

    @staticmethod
    def _visit_turn(doc: Doc, caller_id: str, caller_text: str) -> Doc:
        current: Doc = next((r for r in reversed(doc["transcript"]) if r["speaker"] == "caller"), {})
        if current.get("id") != caller_id or current.get("text", "").strip() != caller_text.strip():
            raise DeskError("The current customer request has not been recorded.", 409)
        return current

    @staticmethod
    def _existing_visit_availability(doc: Doc) -> Doc | None:
        parent = next((a for a in reversed(doc["actions"]) if a["tool"] == "book_service_visit"), None)
        if not parent:
            return None
        attempt = parent["payload"].get("result", {})
        if attempt.get("errorCode") == "slot_unavailable":
            return None
        slot = attempt.get("slot") or parent["payload"]["arguments"].get("slot")
        reference = public_ref(doc["id"])
        if attempt.get("bookingVerified") or (doc.get("_visitWork") or {}).get("eventId"):
            status, message = "already_booked", f"This call already has a confirmed specialist visit for {slot}."
        elif parent["status"] == "Running":
            status, message = "booking_in_progress", "Your visit request is still processing."
        else:
            status, message = "booking_needs_review", "The outcome of your earlier visit request needs verification."
        result = normalized("get_available_visit_slots", {"externalId":reference, "reference":reference, "slot":slot,
            "state":status, "slots":[], "bookingVerified":status == "already_booked",
            "messageId":action_proofs(doc).get("send_receipt", {}).get("messageId"), "confirmation":message},
            doc["mode"], "Firestore booking")
        result["status"] = status
        return result

    async def available_visit_slots(self, sid: str, date_text: str, caller_id: str, caller_text: str) -> Doc:
        doc = await self.store.get(sid)
        turn = self._visit_turn(doc, caller_id, caller_text)
        allow_agent(doc, "get_available_visit_slots")
        if not verified_profile(doc):
            raise DeskError("Sign in and complete your service profile to check available visits.", 403)
        if existing := self._existing_visit_availability(doc):
            return existing
        moment = datetime.now(IST)
        anchor = datetime.fromisoformat(turn["time"]).astimezone(IST).date()
        # Bind the lookup to the caller's date. A follow-up may refer to the day just discussed.
        try:
            day = dated_text(caller_text.casefold(), anchor)
            if not day:
                day = next((parsed for row in reversed(doc["transcript"][-12:]) if row["speaker"] == "caller"
                            and (parsed := dated_text(row["text"].casefold(), datetime.fromisoformat(row["time"]).astimezone(IST).date()))), None)
            if not day and (confirmed(caller_text) or re.search(r"that day|then|ఆ రోజు", caller_text, re.I)):
                earlier = next((row for row in reversed(doc["transcript"][:-1]) if row["speaker"] == "agent"), None)
                if earlier:
                    proposed = dated_text(earlier["text"].casefold(), anchor)
                    supplied = dated_text(date_text.casefold(), anchor)
                    day = proposed if proposed and supplied and proposed[0] == supplied[0] else None
            if not day or day[0] < moment.date():
                raise DeskError("Ask which future day the customer wants to check.", 422)
            result = await visit_slots.offer(self.store, sid, day[0], await field_settings(self.store), moment, request_text=caller_text)
        except (ToolError, ValueError) as exc:
            raise DeskError("The dispatch calendar could not confirm availability for that day.", 422) from exc
        def remember(record: Doc) -> None:
            self._visit_turn(record, caller_id, caller_text)
            if self._existing_visit_availability(record) is None:
                record["_availableVisits"] = result
                record.pop("_visitOffer", None)
        updated = await self.store.update(sid, remember)
        if existing := self._existing_visit_availability(updated):
            return existing
        labels = ", ".join(row["localTime"] for row in result["slots"])
        empty_message = ("No available visits in the requested part of that day." if result.get("requestedPeriod")
                         else "No available visits on that day.")
        receipt = normalized("get_available_visit_slots", {**result, "externalId": public_ref(sid),
            "confirmation": f"Available times on {result['date']} in India: {labels}." if labels else empty_message},
            doc["mode"], "Google Calendar and Firestore")
        if result.get("reasonCode") == "no_slots_in_requested_period":
            receipt["status"] = "no_slots"
        return receipt

    async def book_requested_visit(self, sid: str, args: Doc, caller_id: str, caller_text: str) -> Doc:
        doc = await self.store.get(sid)
        current = self._visit_turn(doc, caller_id, caller_text)
        clause = booking_clause(caller_text)
        if VISIT_REFUSAL.search(clause) or NO_ACTION.search(clause) or callback_requested(clause):
            raise DeskError("A technician visit needs a request from the customer.", 422)
        anchor = datetime.fromisoformat(current["time"]).astimezone(IST)
        slot = visit_slot(clause, anchor.date())
        held = doc.get("_availableVisits") or {}
        if not slot:
            slot = held_selection(clause, held, anchor)
        nearby = doc["transcript"][-14:]
        if not slot and held and confirmed(clause):
            prior_agent = next((r for r in reversed(nearby[:-1]) if r["speaker"] == "agent"), None)
            if prior_agent:
                slot = held_selection(prior_agent["text"], held, anchor)
        pending = bool(doc.get("_pendingVisit") or held or doc.get("_visitOffer") or
                       any(VISIT_TOPIC.search(r["text"]) or VISIT.search(r["text"]) for r in nearby[:-1]))
        explicit = bool(VISIT.search(clause) or INDIC_VISIT.search(clause) or (pending and BOOK_WORD.search(clause)))
        previous = doc.get("_visitOffer") or {}
        if previous and confirmed(clause) and previous.get("callerTurn") != caller_id:
            for_previous = not re.search(r"\d|morning|evening|today|tomorrow|రేపు", clause, re.I)
            if for_previous or slot == previous["arguments"]["slot"]:
                return await self.invoke(sid, "book_service_visit", previous["arguments"], call_id=caller_id+"-book_service_visit")
        if not (explicit or (slot and pending)) or (AVAILABLE.search(clause) and not BOOK_WORD.search(clause)):
            raise DeskError("A technician visit needs a request from the customer.", 422)
        if not slot and explicit and not re.search(r"\d|tomorrow|today|రేపు", clause, re.I):
            slot = next((known for r in reversed(nearby[:-1]) if r["speaker"] == "caller" and
                        (known := visit_slot(r["text"], datetime.fromisoformat(r["time"]).astimezone(IST).date()))), None)
        if not slot:
            raise DeskError("Ask for the requested visit day and time.", 422)
        appliance = args.get("appliance") or appliance_in(" ".join(r["text"] for r in nearby if r["speaker"] == "caller"))
        if not appliance:
            raise DeskError("Ask which appliance needs a visit.", 422)
        try:
            args = validated("book_service_visit", {**args, "appliance":appliance, "slot":slot}, sid)
            await self._prepare_visit(sid, args, doc, direct_turn=caller_id)
        except ToolError as exc:
            raise DeskError(str(exc), 422) from exc
        return await self.invoke(sid, "book_service_visit", args, call_id=caller_id+"-book_service_visit")

    async def _prepare_visit(self, sid: str, args: Doc, doc: Doc, *, direct_turn: str = "") -> Doc:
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
        hours = await field_settings(self.store)
        local = slot.astimezone(IST)
        if (local.strftime("%H:%M") < hours["workingStart"] or
                (local + timedelta(hours=1)).date() != local.date() or
                (local + timedelta(hours=1)).strftime("%H:%M") > hours["workingEnd"]):
            raise ToolError(f"Choose a one-hour visit within {hours['workingStart']}–{hours['workingEnd']} IST.")
        turns = [t for t in doc["transcript"] if t["speaker"] == "caller"]
        if not direct_turn and (len(turns) < 2 or not any(t["speaker"] == "agent" for t in doc["transcript"])):
            raise ToolError("Ask the customer a diagnostic question and confirm their preferred appointment time.")
        ref = public_ref(sid)
        device = iot_voice.evidence(doc, args["appliance"])
        offer = {"arguments":args, **({"iotDevice":device} if device else {}), "callerTurn":turns[-1]["id"], "callerCount":len(turns), "profileVersion":fingerprint(sid,"contact",profile)}
        if direct_turn:
            offer["authorizedTurn"] = direct_turn
        await self.store.update(sid, lambda current: current.update(_visitOffer=offer, customerProfile=profile))
        return {"externalId":ref, "confirmation":f"Service address in {address['city']}, phone ending in {profile['phone'][-4:]}, "
                + f"requested appointment {slot.strftime('%d %B at %I:%M %p')} India time.",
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
        completion = await self._final_confirmation(sid)
        mail = completion.get("finalConfirmation") or {}
        sent = mail.get("status") == "accepted"
        return {"externalId": ticket or mail.get("reference") or public_ref(sid),
                "confirmation": "I have recorded that your issue was resolved during this contact." +
                                (" Your service summary has been emailed." if sent else ""),
                "firstContactFix": True, "customerEmailAccepted": sent}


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
        pending_copy = next((r for r in related if r.get("ticketId") and (r.get("workspaceStatus") == "pending" or
                            (r["kind"] == "ticket" and r.get("status") == "resolved"))), None)
        if pending_copy and os.getenv("VYLKOR_FCR_TASK_QUEUE"):
            record = await read_user_resource(self.store, "tickets", pending_copy["ticketId"])
            if record.get("customerUid") == owner and record.get("sessionId"):
                try:
                    source = await self.store.get(record["sessionId"])
                except KeyError:
                    source = {}
                if source.get("customerUid") == owner:
                    await ensure_queued(self.store, source)
                    await self._queue_visit_paperwork(source)
        latest = related[0]
        booked = next((r for r in related if r["kind"] == "booking"), selected) if selected["kind"] != "escalation" else selected
        identity = booked.get("ticketId") or booked["reference"]
        words = [f"Your {booked['kind']} {identity} is {booked['status']}."]
        if booked.get("slot"):
            words.append("Scheduled for " + slot_time(booked["slot"]).strftime("%d %B at %I:%M %p") + " India time.")
        if booked.get("workspaceStatus") == "pending":
            words.append("The appointment is confirmed. Its paperwork and email receipts are still pending.")
        elif booked.get("workspaceStatus") == "review_needed":
            words.append("The appointment is confirmed. Some paperwork or email receipts require review.")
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
        await visit_slots.reserve(self.store, sid, slot_time(slot), datetime.now(IST))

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
                or not turns or (offer.get("authorizedTurn") != turns[-1]["id"] and
                    (len(turns) <= offer["callerCount"] or not confirmed(turns[-1]["text"])))):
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
        device = offer.get("iotDevice") or {}
        if device:
            note = iot_voice.service_note(device)[:410]
            issue = issue[:497 - len(note)] + " | " + note
        ticket = await step("create_ticket", {"appliance":args["appliance"], "issue":issue[:500]})
        parts: list[Doc] = [ticket]
        booking: Doc = {}
        if ticket.get("success"):
            tid = ticket["ticketId"]
            details = {"ticketId":tid, "slot":args["slot"]}
            booking = await step("book_dispatch",details)
            parts.append(booking)
            if booking.get("errorCode") == "slot_unavailable":
                await visit_slots.release_declined(self.store, sid, slot_time(args["slot"]))
            if booking.get("success"):
                ref = public_ref(sid)
                summary = "Specialist visit scheduled."
                await self.store.record_booking({"customerUid":owner, "sessionId":sid, "reference":ref,
                    "ticketId":tid, "appliance":args["appliance"], "slot":booking["slot"], "status":"scheduled",
                    **({"iotDevice":device} if device else {}),
                    "eventId":booking["eventId"], "queue":"Technical Specialist Dispatch", "latestUpdate":summary, "updatedAt":now(),
                    **({"workspaceStatus":"pending"} if os.getenv("VYLKOR_FCR_TASK_QUEUE") else {})})
                if os.getenv("VYLKOR_FCR_TASK_QUEUE"):
                    work = {"state":"enqueue_pending", "arguments":args, "ticketId":tid,
                            "eventId":booking["eventId"], "owner":owner, "createdAt":now()}
                    doc = await self.store.update(sid, lambda record: record.setdefault("_visitWork", work))
                    _, companions = await asyncio.gather(self._queue_visit_paperwork(doc),
                                                         self._visit_companions(sid, args, tid, queued=False))
                    parts.extend(companions)
                else:
                    parts.extend(await self._visit_companions(sid, args, tid, queued=False))
        elapsed = round((time.monotonic()-started)*1000)
        await self.store.update(sid, lambda current: current.update(workspaceToolMs=elapsed))
        receipt = self._visit_result(sid, args, mode, ticket, booking, parts, elapsed)
        if (os.getenv("VYLKOR_FCR_TASK_QUEUE") and booking.get("success")
                and not (state.get("sourceChannel") == "google-cx" and receipt.get("paperworkPending"))):
            receipt["workspaceStatus"] = ("degraded" if receipt.get("optionalIssues") else "complete") if receipt["success"] else "pending"
            if receipt["success"]:
                def completed(record: Doc) -> None:
                    record["_visitWork"].update(state="complete", updatedAt=now())
                    record["finalConfirmation"] = {"status":"accepted", "messageId":receipt["messageId"],
                                                   "reference":ticket["ticketId"], "workflow":"service-receipt"}
                def finish_booking(row: Doc) -> None:
                    if row.get("sessionId") != sid or row.get("customerUid") != owner:
                        raise DeskError("Original booking ownership changed.", 409)
                    row["workspaceStatus"] = receipt["workspaceStatus"]
                await asyncio.gather(self.store.update(sid, completed),
                                     self.store.resource("bookings", public_ref(sid), finish_booking))
        return receipt

    async def _queue_visit_paperwork(self, doc: Doc) -> None:
        work = doc.get("_visitWork") or {}
        if work.get("state") != "enqueue_pending":
            return
        try:
            await enqueue_receipt(doc["id"], os.environ["VYLKOR_FCR_TASK_QUEUE"], visit_work=True)
        except Exception:
            # End-of-call and owned ticket lookups retry the same named task.
            return
        def queued(record: Doc) -> None:
            if record["_visitWork"]["state"] == "enqueue_pending":
                record["_visitWork"]["state"] = "queued"
        await self.store.update(doc["id"], queued)

    async def _visit_companions(self, sid: str, args: Doc, tid: str, *, queued: bool) -> list[Doc]:
        async def step(name: str, data: Doc, policy: Doc | None = None) -> Doc:
            try:
                return await self.invoke(sid, name, data, call_id="visit-paperwork-" + name,
                                         _within_booking=True, _receipt_work=queued, _policy=policy)
            except Exception as exc:
                return {"name":name, "success":False, "status":"error", "timestamp":now(), "error":safe_failure(exc, True)}
        details = {"ticketId":tid, "slot":args["slot"]}
        async def document() -> Doc:
            try:
                policy = await self._booking_policy(sid, args["appliance"])
            except Exception:
                policy = None
            return await step("create_service_document", {**details, "appliance":args["appliance"],
                                                          "summary":"Specialist visit scheduled."}, policy)
        work = [step("append_ledger", {**details, "appliance":args["appliance"], "customer":"Service caller"}),
                step("publish_visit_reference", details), document()]
        if os.getenv("GOOGLE_SLIDES_ID"):
            work.append(step("generate_slides", {}))
        parts = list(await asyncio.gather(*work))
        if zendesk_enabled():
            parts.append(await step("sync_zendesk_booking", details))
        parts.extend(await asyncio.gather(step("send_receipt", details), step("send_dispatch", details)))
        return parts

    async def finish_visit_paperwork(self, sid: str) -> Doc:
        state = await self.store.get(sid)
        work = state.get("_visitWork") or {}
        if not work or not verified_profile(state) or state["customerUid"] != work["owner"]:
            raise DeskError("A verified customer booking is required.", 403)
        if work["state"] in {"complete", "review_needed"}:
            return {"status":work["state"]}
        parent: Doc = next((a for a in reversed(state["actions"]) if a["tool"] == "book_service_visit"), {})
        if parent.get("status") == "Running":
            raise DeskError("Booking receipt is still being recorded.", 503)
        proofs = action_proofs(state)
        ticket, booking = proofs.get("create_ticket", {}), proofs.get("book_dispatch", {})
        if (not parent or not booking.get("eventId") or booking["eventId"] != work["eventId"] or
                booking.get("ticketId") != work["ticketId"] or ticket.get("ticketId") != work["ticketId"]):
            raise DeskError("Original Calendar and customer ticket receipts are required.", 503)
        receipt_steps = await self._visit_companions(sid, work["arguments"], work["ticketId"], queued=True)
        if any("already in progress" in step.get("error", "") for step in receipt_steps):
            raise DeskError("The paperwork task is already running.", 503)
        elapsed = max(0, round((datetime.fromisoformat(now())-datetime.fromisoformat(work["createdAt"])).total_seconds()*1000))
        receipt = self._visit_result(sid, work["arguments"], state["mode"], ticket, booking, [ticket, booking, *receipt_steps], elapsed)
        status = "complete" if receipt["success"] else "review_needed"
        def finish(doc: Doc) -> None:
            action = next(item for item in doc["actions"] if item["id"] == parent["id"])
            receipt["workspaceStatus"] = "degraded" if receipt["success"] and receipt.get("optionalIssues") else status
            self._finish_action(action, receipt, TOOLS["book_service_visit"]["status"] if receipt["success"] else "Review needed")
            doc["_visitWork"].update(state=status, updatedAt=now())
            if receipt.get("messageId"):
                doc["finalConfirmation"] = {"status":"accepted", "messageId":receipt["messageId"],
                    "reference":work["ticketId"], "workflow":"service-receipt"}
        def booking_status(row: Doc) -> None:
            if row.get("sessionId") != sid or row.get("customerUid") != work["owner"] or row.get("eventId") != work["eventId"]:
                raise DeskError("The paperwork receipt no longer matches the booking.", 409)
            row["workspaceStatus"] = "degraded" if receipt["success"] and receipt.get("optionalIssues") else status
        await self.store.resource("bookings", public_ref(sid), booking_status)
        await self.store.update(sid, finish)
        return {"status":status}

    def _visit_result(self, sid: str, args: Doc, mode: str, ticket: Doc, booking: Doc,
                      parts: list[Doc], elapsed: int) -> Doc:
        outputs = [self._short(p) for p in parts]
        if not booking.get("success"):
            return {"name":"book_service_visit", "mode":mode, "success":False, "status":"error", "timestamp":now(),
                    "externalId":ticket.get("ticketId"), "proofUrl":None, "steps":outputs, "data":{"steps":outputs},
                    "confirmation":"An appointment has not been verified.", "error":parts[-1].get("error","Booking failed."),
                    "errorCode":parts[-1].get("errorCode"), "workspaceToolMs":elapsed}
        by_name = {p["name"]:p for p in parts if p["success"]}
        core_complete = bool(by_name.get("send_receipt", {}).get("messageId"))
        optional_issues = [p["name"] for p in parts if not p["success"] and p["name"] != "send_receipt"]
        if (by_name.get("sync_zendesk_booking") or {}).get("ticketingMode") == "FIRESTORE NATIVE":
            optional_issues.append("sync_zendesk_booking")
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
        if (zd := by_name.get("sync_zendesk_booking")) and zd.get("zendeskTicketId"):
            raw.update(zendeskTicketId=zd["zendeskTicketId"], customerZendeskUrl=zd["customerUrl"])
        if deck := by_name.get("generate_slides"):
            raw.update(presentationId=deck["presentationId"], presentationUrl=deck.get("proofUrl"))
        result = normalized("book_service_visit",raw,mode,"Google Workspace")
        result["optionalIssues"] = optional_issues
        result["data"]["optionalIssues"] = optional_issues
        if not core_complete:
            result.update(success=False, status="partial", error="Calendar booked. Customer email needs verification.")
        return result

    async def _run_provider(self, sid: str, name: str, args: Doc, doc: Doc) -> Doc:
        if not is_connected(doc):
            raise ToolError("Live providers are unavailable.")
        if name == "book_service_visit":
            return await self._book(sid,args,"live")
        if name == "get_ticket_status":
            raw = await self._ticket_status(args,doc)
        elif name in {"diagnose_or_reset_appliance", "send_appliance_remote_command"}:
            observed = await iot_voice.device_action(self.store, doc, args, sid, remote=name == "send_appliance_remote_command")
            if observed is not None:
                result = normalized(name, observed, "live", TOOLS[name]["provider"])
                if observed.get("success") is False:
                    result.update(success=False, status="needs_input" if observed["state"] == "needs_input" else "pending")
                return result
            raw = await diagnose_or_reset(self.store, doc, args, sid)
        elif name == "record_first_contact_fix":
            raw = await self._record_resolution(sid,args,doc)
        elif name == "prepare_service_visit":
            raw = await self._prepare_visit(sid,args,doc)
        elif name in {"sync_zendesk_booking", "sync_zendesk_complaint"}:
            ticket_id = args["ticketId"]
            existing = await read_user_resource(self.store, "tickets", ticket_id)
            if existing.get("customerUid") != doc.get("customerUid") or existing.get("sessionId") != sid:
                raise ToolError("Cannot link a Zendesk ticket outside this customer session.")
            async with httpx.AsyncClient(timeout=12) as client:
                provider = Zendesk(client)
                try:
                    if name == "sync_zendesk_booking":
                        raw = await provider.booking({**doc, "_complaintZendesk": existing}, args)
                    else:
                        raw = await provider.complaint(doc, self._complaint_links(args, doc), ticket_id)
                except ZendeskAccessUnavailable:
                    return normalized(name, firestore_ticket(ticket_id), "live", "Firestore")
            def link(ticket: Doc) -> None:
                if ticket.get("customerUid") != doc.get("customerUid") or ticket.get("sessionId") != sid:
                    raise ToolError("Cannot bind a Zendesk ticket outside this customer session.")
                for field in ("zendeskTicketId", "zendeskTenant", "zendeskExternalId"):
                    ticket[field] = raw[field]
            await self.store.resource("tickets", args["ticketId"], link)
        elif name in COMPLAINT_STEPS:
            async with httpx.AsyncClient(timeout=18) as client:
                live = LiveTools(client, sid, doc)
                if name == "create_complaint_document":
                    raw = await live.create_service_document({**args, "summary": "Complaint received. No visit scheduled."})
                elif name == "append_complaint_ledger":
                    raw = await live.write_row(required_id("GOOGLE_SHEET_ID"), os.getenv("GOOGLE_SHEET_RANGE", "Service!A:F"),
                                               [public_ref(sid), args["appliance"], "", "COMPLAINT RECEIVED"])
                else:
                    raw = await send_complaint_mail(live.gateway, sid, doc, args["ticketId"],
                            action_proofs(doc).get("sync_zendesk_complaint", {}), self._complaint_links(args, doc))
        elif name in {"create_ticket","update_ticket"}:
            raw = await durable_resource(self.store,name,args,sid,doc.get("customerUid",""))
        else:
            if name == "generate_slides":
                args = {**args,"metrics":await self.metrics("live",fresh=True)}
            raw = await ToolHub(context=doc).execute(name,args,sid)
        if name == "generate_slides":
            raw["metrics"] = args["metrics"]
        return normalized(name,raw,"live",TOOLS[name]["provider"])

    @staticmethod
    def _complaint_links(args: Doc, doc: Doc) -> Doc:
        proofs = action_proofs(doc)
        return {**args, "documentUrl": proofs.get("create_complaint_document", {}).get("proofUrl"),
                "ledgerUrl": proofs.get("append_complaint_ledger", {}).get("proofUrl")}

    async def _complaint(self, sid: str, args: Doc, call_id: str | None) -> Doc:
        ticket = await self.invoke(sid, "create_ticket", args, call_id, _within_booking=True, _standalone_complaint=True)
        if not ticket.get("success"):
            return ticket
        state = await self.store.get(sid)
        if any(a["tool"] == "book_service_visit" for a in state["actions"]):
            return ticket
        original = next(a["payload"]["arguments"] for a in state["actions"] if a["tool"] == "create_ticket")
        details = {"ticketId": ticket["ticketId"], "appliance": original["appliance"], "issue": original["issue"]}
        async def step(name: str) -> Doc:
            return await self.invoke(sid, name, details, _within_booking=True)
        steps = list(await asyncio.gather(step("create_complaint_document"), step("append_complaint_ledger")))
        if zendesk_enabled():
            steps.append(await step("sync_zendesk_complaint"))
        if all(s.get("success") for s in steps):
            steps.append(await step("send_complaint_receipt"))
        result = {**ticket, "steps": [self._short(s) for s in steps]}
        if zd := next((s for s in steps if s["name"] == "sync_zendesk_complaint" and s["success"] and s.get("zendeskTicketId")), None):
            result.update(zendeskTicketId=zd["zendeskTicketId"], customerZendeskUrl=zd["customerUrl"])
        if all(s.get("success") for s in steps):
            result["confirmation"] = f"I’ve recorded your complaint as {ticket['ticketId']} and sent your confirmation by email."
        else:
            result.update(success=False, status="partial", confirmation=f"I’ve recorded your complaint as {ticket['ticketId']}. Some confirmation details are still pending.")
        return result

    def _authorize_agent_tool(self, doc: Doc, name: str, args: Doc, call_id: str | None) -> None:
        allow_agent(doc, name)

    async def invoke(self, sid: str, name: str, args: Doc, call_id: str | None = None, *, _within_booking: bool = False, _policy: Doc | None = None,
                     _receipt_work: bool = False, _standalone_complaint: bool = False) -> Doc:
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
        if name == "get_available_visit_slots":
            current = await self.store.get(sid)
            turn: Doc = next((r for r in reversed(current["transcript"]) if r["speaker"] == "caller"), {})
            return await self.available_visit_slots(sid, args["date"], turn.get("id", ""), turn.get("text", ""))
        if name == "create_ticket" and not _within_booking:
            return await self._complaint(sid, args, call_id)
        if name in COMPLAINT_STEPS and not _within_booking:
            raise DeskError("This action runs inside a registered complaint workflow.", 422)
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
        if name == "send_appliance_remote_command" or (name == "diagnose_or_reset_appliance" and
                (args["operation"] == "diagnose" or (await self.store.get(sid)).get("_iotDevice"))):
            reads.add(name)
        once = {"book_service_visit", "create_ticket", "book_dispatch", "publish_visit_reference", "append_ledger", "create_service_document", "send_receipt", "send_dispatch", "sync_zendesk_booking"}
        once.update(COMPLAINT_STEPS)
        semantic = {} if name in once else args
        key = fingerprint(sid, name, semantic) if name not in reads else fingerprint(sid, name, {"observation": call_id or aid})
        def visit_workflow(current: Doc) -> bool:
            return name in {"prepare_service_visit", "book_service_visit"} or bool(
                _within_booking and current.get("_visitOffer") and
                any(a["tool"] == "book_service_visit" and a["status"] == "Running" for a in current["actions"]))
        def authorize(current: Doc) -> None:
            if not _receipt_work:
                self._authorize_agent_tool(current, "book_service_visit" if visit_workflow(current) else name, args, call_id)
                return
            work = current.get("_visitWork") or {}
            if (not _within_booking or work.get("owner") != current.get("customerUid") or not verified_profile(current)
                    or name not in {"append_ledger", "publish_visit_reference", "create_service_document", "generate_slides",
                                    "sync_zendesk_booking", "send_receipt", "send_dispatch"}
                    or (name != "generate_slides" and (args.get("ticketId") != work.get("ticketId")
                        or args.get("slot") != work.get("arguments", {}).get("slot")))):
                raise DeskError("The original customer appointment does not authorize this receipt.", 403)
        def reserve(doc: Doc) -> None:
            authorize(doc)
            if _standalone_complaint and not complaint_authorized(doc["transcript"]):
                raise DeskError("Ask whether the caller would like a complaint opened and wait for their agreement.", 422)
            bind_call(doc, call_id, name, args)
            if name == "book_service_visit" and not any(a["tool"] == name for a in doc["actions"]):
                offer = doc.get("_visitOffer") or {}
                turns = [t for t in doc["transcript"] if t["speaker"]=="caller"]
                if (any((offer.get("arguments") or {}).get(k) != args[k] for k in ("slot","appliance")) or
                        not turns or (offer.get("authorizedTurn") != turns[-1]["id"] and
                        (len(turns)<=offer.get("callerCount",0) or not confirmed(turns[-1]["text"])))):
                    raise DeskError("A confirmed visit offer and the customer's subsequent agreement are required.",422)
            if doc["risks"] and name != "get_ticket_status" and not _receipt_work and not visit_workflow(doc):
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
                different = any(args.get(k) and previous["payload"]["arguments"].get(k)
                                and args[k] != previous["payload"]["arguments"][k] for k in ("slot", "appliance"))
                if name not in {"book_service_visit", "book_dispatch"} or not different:
                    return
                if previous["payload"].get("result", {}).get("errorCode") != "slot_unavailable":
                    raise DeskError("A different visit was already requested for this call.")
                # A proven conflict preceded the Calendar write. Keep its audit record,
                # and admit the customer's new selection under the normal booking key.
                previous["requestKey"] = fingerprint(sid, name + "-declined", {"action":previous["id"]})
            if len(doc["actions"]) >= 32:
                raise DeskError("Call action limit reached.", 429)
            if doc["status"] == "ready":
                doc["status"] = "active"
            item = self.action(aid, name, args, doc["mode"], key)
            item["callId"] = call_id
            doc["actions"].append(item)
        doc = await self.store.update(sid, reserve)
        if doc["status"] == "escalated" and name != "get_ticket_status" and not _receipt_work and not visit_workflow(doc):
            await asyncio.shield(self._schedule_dispatch(sid))
        authorize(doc)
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
            authorize(await self.store.get(sid))
            result = payload_for_export(await self._run_provider(sid,name,args,{**doc,"_bookingPolicy":_policy} if _policy else doc))
            status = TOOLS[name]["status"] if result["success"] else "Review needed"
        except Exception as exc:
            msg = safe_failure(exc, doc["mode"] == "live")
            result = {"name": name, "mode": doc["mode"], "success": False, "status": "error", "timestamp": now(), "data": {},
                      "externalId": None, "proofUrl": None, "error": msg,
                      "confirmation": msg if name == "diagnose_or_reset_appliance" else "The action could not be verified."}
            if isinstance(exc, SlotUnavailable):
                result["errorCode"] = "slot_unavailable"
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
