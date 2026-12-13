"""HTTP connections and durable follow-up work owned by the Google telephone channel."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
import hashlib
import json
import logging
import os
import re
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

import httpx
from google.api_core.exceptions import GoogleAPICallError
from google.auth.exceptions import GoogleAuthError
from starlette.applications import Starlette

from vylkor_mcp import TOOLS, ToolError, validated
from vylkor_mcp.appointment_time import dated_text
from vylkor_mcp.common import IST, fingerprint
from vylkor_mcp.live import LiveTools
from vylkor_mcp.zendesk import enabled as zendesk_enabled
from .cloud_auth import adc_token
from .customer_auth import read, signed
from .field_data import settings
from .call_outcomes import verified_profile
from .phone_periods import requested_daypart
from . import visit_slots
from .phone_device_intent import phone_telemetry_intent
from .text_intent import AVAILABLE, BOOK_WORD, appliance_in, callback_requested, visit_slot
from .operations import active_priority_followup, is_connected, normalized, safe_failure
from .service import Desk, DeskError, allow_agent
from .storage import Doc, Store, now

_clients: WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = WeakKeyDictionary()
logger = logging.getLogger(__name__)


def phone_http() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(8.0, connect=2.5, pool=2.0),
            limits=httpx.Limits(max_connections=24, max_keepalive_connections=12, keepalive_expiry=60),
            follow_redirects=False,
        )
        _clients[loop] = client
    return client


@asynccontextmanager
async def phone_lifespan(_: Starlette) -> AsyncIterator[None]:
    try:
        yield
    finally:
        client = _clients.pop(asyncio.get_running_loop(), None)
        if client:
            await client.aclose()


_SLOT_QUERY = re.compile(
    r"\b(?:what|which|what other|show me|list|check|any)\b.{0,32}\b(?:time slots?|slots?|appointment times?|visit times?)\b"
    r"|\b(?:times?|slots?)\b.{0,24}\b(?:do you have|open|available)\b|समय.{0,18}खाली|समय.{0,15}मिल|நேர.{0,18}கிடை|எந்த.{0,10}நேர|ఏ.{0,8}సమయ|ಯಾವ.{0,10}ಸಮಯ",
    re.I,
)
_TIME_WORDS = re.compile(r"\b(?:times?|slots?|visits?|appointments?|technician|specialist|availability)\b|సమయ|స్లాట్|విజిట్|समय|स्लॉट|நேர|ஸ்லாட்|ಸಮಯ", re.I)


def availability_date(doc: Doc, turn: Doc) -> date | None:
    text = str(turn["text"]).strip()
    anchor = datetime.fromisoformat(turn["time"]).astimezone(IST).date()
    if callback_requested(text):
        return None
    try:
        asked = bool(_SLOT_QUERY.search(text) or (AVAILABLE.search(text) and _TIME_WORDS.search(text)))
        if BOOK_WORD.search(text) and visit_slot(text, anchor) and not _SLOT_QUERY.search(text):
            return None
        parsed = dated_text(text.casefold(), anchor)
        earlier = [r for r in doc.get("transcript", []) if r.get("speaker") == "caller" and r.get("id") != turn["id"]][-3:]
        prior_availability = bool(earlier and (AVAILABLE.search(earlier[-1]["text"]) or _SLOT_QUERY.search(earlier[-1]["text"])))
        if not asked and prior_availability and requested_daypart(text).label and not BOOK_WORD.search(text):
            asked = True
        if parsed and not asked:
            # A date-only answer may complete the caller's immediately preceding availability request.
            remainder = re.sub(r"\b(?:on|for|please|then)\b|[\s.,?!]", "", parsed[1], flags=re.I)
            asked = not remainder and prior_availability
        if not asked:
            return None
        if parsed:
            return parsed[0]
        for row in reversed(earlier):
            if previous := dated_text(row["text"].casefold(), datetime.fromisoformat(row["time"]).astimezone(IST).date()):
                return previous[0]
    except (ValueError, OverflowError):
        return None
    return None


async def preview_visit_slots(store: Store, sid: str, doc: Doc, turn: Doc, *, hold: bool = False) -> Doc:
    Desk._visit_turn(doc, turn["id"], turn["text"])
    allow_agent(doc, "get_available_visit_slots")
    day = availability_date(doc, turn)
    moment = datetime.now(IST)
    if day is None or day < moment.date():
        raise DeskError("Ask which future day the customer wants to check.", 422)
    start = datetime.combine(day, time.min, IST)
    period = requested_daypart(turn["text"])
    if hold and not verified_profile(doc):
        raise DeskError("A verified customer profile is required to hold visit times.", 403)
    if hold and (existing := Desk._existing_visit_availability(doc)):
        from .voice_facts import voice_facts
        return voice_facts(existing)
    until = moment + timedelta(minutes=visit_slots.HOLD_MINUTES)
    key = visit_slots.schedule_key()
    try:
        async with asyncio.timeout(8):
            hours, reservations, external = await asyncio.gather(
                settings(store), read(store, "vylkor_dispatch_slots", key),
                LiveTools(phone_http(), sid).dispatch_busy(start, start + timedelta(days=1)),
            )
            candidates = [at for at in visit_slots.working_slots(day, hours, moment) if period.allows(at.hour)]
            def open_times(rows: list[Doc]) -> list[datetime]:
                busy = external + [(r["start"], r["end"]) for r in rows]
                return [at for at in candidates if not any(a < at.timestamp()+3600 and b > at.timestamp() for a,b in busy)]
            if hold:
                def reserve(schedule: Doc) -> None:
                    rows = [r for r in visit_slots.active_rows(schedule, moment.timestamp())
                            if r["sessionId"] != sid or "holdUntil" not in r]
                    # A simultaneous confirmed visit supersedes any temporary offer.
                    if not any(r["sessionId"] == sid for r in rows):
                        rows.extend({"sessionId":sid, "start":at.timestamp(), "end":at.timestamp()+3600,
                                     "holdUntil":until.timestamp()} for at in open_times(rows)[:5])
                    if len(rows) > 2000:
                        raise ToolError("The dispatch schedule is full.")
                    schedule["visits"] = rows
                allocated = await store.resource("vylkor_dispatch_slots", key, reserve)
                times = sorted(datetime.fromtimestamp(r["start"], IST) for r in allocated["visits"]
                               if r["sessionId"] == sid and "holdUntil" in r)
            else:
                times = open_times(visit_slots.active_rows(reservations, moment.timestamp()))
    except (httpx.HTTPError, GoogleAPICallError, ToolError, TimeoutError, ValueError, KeyError, OverflowError) as exc:
        raise DeskError("The dispatch calendar could not confirm availability for that day.", 503) from exc
    result: Doc = {"status":"available" if times else "no_slots", "date":day.isoformat(), "timezone":"Asia/Kolkata",
                   "held":bool(hold and times), "slots":[{"slot":at.isoformat(), "localTime":at.strftime("%I:%M %p").lstrip("0")}
                                                         for at in times]}
    if period.label:
        result["requestedPeriod"] = period.label
        if not times:
            result["reasonCode"] = "no_slots_in_requested_period"
    if hold:
        result["holdExpiresAt"] = until.isoformat()
        def remember(state: Doc) -> None:
            Desk._visit_turn(state, turn["id"], turn["text"])
            if verified_profile(state) and state.get("customerUid") == doc.get("customerUid") and not Desk._existing_visit_availability(state):
                state["_availableVisits"] = result
                state.pop("_visitOffer", None)
        updated = await store.update(sid, remember)
        if existing := Desk._existing_visit_availability(updated):
            from .voice_facts import voice_facts
            return voice_facts(existing)
    return result


def route_signature(doc: Doc) -> str:
    pending = [(case.get("reference"), case.get("reason")) for key in ("escalation", "_specialistCase")
               if (case := doc.get(key) or {}).get("routingStatus") == "pending"]
    if not pending:
        return ""
    return hashlib.sha256(json.dumps([doc.get("customerUid") or "", pending]).encode()).hexdigest()[:24]


async def enqueue_handoff(sid: str, phase: str, signature: str) -> None:
    queue = os.environ["VYLKOR_FCR_TASK_QUEUE"]
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    region = os.environ["GOOGLE_CLOUD_LOCATION"]
    origin = urlsplit(os.environ["PUBLIC_BASE_URL"])
    if (phase not in {"route", "close", "resolution"} or not re.fullmatch(r"[0-9a-f]{32}", sid)
            or not re.fullmatch(r"[a-z0-9-]+", project) or not re.fullmatch(r"[a-z0-9-]+", region)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", queue) or not re.fullmatch(r"[a-z0-9]+", signature)
            or origin.scheme != "https" or not origin.hostname or origin.username or origin.password
            or origin.path not in {"/", ""} or origin.query or origin.fragment):
        raise ValueError("Invalid telephone work destination.")
    parent = f"projects/{project}/locations/{region}/queues/{queue}"
    # A second case or a newly verified customer can need another delivery on the same phone session.
    name = f"{parent}/tasks/phone-{phase}-{sid}-{signature}"
    ticket = signed("phone-handoff-" + phase, sid, 2 * 86400)
    task = {"name": name, "httpRequest": {"httpMethod": "POST",
            "url": f"https://{origin.netloc}/internal/phone-handoff/{phase}",
            "headers": {"Authorization": "Bearer " + ticket}}}
    access = await asyncio.to_thread(adc_token)
    response = await phone_http().post(f"https://cloudtasks.googleapis.com/v2/{parent}/tasks",
                                       headers={"Authorization": "Bearer " + access}, json={"task": task})
    if response.status_code == 409 and response.json().get("error", {}).get("status") == "ALREADY_EXISTS":
        return
    response.raise_for_status()
    if response.json().get("name") != name:
        raise ValueError("Telephone task was not acknowledged.")


class PhoneDesk(Desk):
    """Use the existing service policy with telephone-specific response and work ordering."""

    def _authorize_agent_tool(self, doc: Doc, name: str, args: Doc, call_id: str | None) -> None:
        # Asynchronous staff follow-up leaves a consenting caller in control of their own
        # telemetry companion. Every reservation and its immediate pre-execution check
        # independently reject a real takeover, hazard, refund or disconnected call.
        case = doc.get("escalation") or {}
        if (name == "diagnose_or_reset_appliance" and doc.get("sourceChannel") == "google-cx"
                and active_priority_followup(doc) and doc.get("status") == "escalated"
                and verified_profile(doc) and not doc.get("risks") and case.get("status") == "waiting"
                and case.get("callerConnected") is True and case.get("reason") in {"MANUAL_REQUEST","TECHNICAL_SPECIALIST"}):
            latest: Doc = next((r for r in reversed(doc.get("transcript", [])) if r["speaker"] == "caller"), {})
            if (latest and call_id == latest["id"] + "-" + name and phone_telemetry_intent(latest["text"]) == args.get("operation")):
                category = appliance_in(latest["text"])
                if not category:
                    prior: Doc = next((a for a in reversed(doc.get("actions", [])) if a.get("success") and a["tool"] == name), {})
                    category = (prior.get("payload") or {}).get("arguments", {}).get("appliance")
                if category and category == args.get("appliance"):
                    return
        super()._authorize_agent_tool(doc, name, args, call_id)

    async def snapshot(self, doc: Doc) -> Doc:
        # Telephone tools consume only private projected facts. Global dashboard counts never enter speech.
        return doc

    async def _after_input(self, doc: Doc, wait: bool) -> Doc:
        signature = route_signature(doc)
        if not signature:
            return doc
        if os.getenv("VYLKOR_FCR_TASK_QUEUE"):
            if doc.get("_phoneRouteTask") == signature:
                return doc
            try:
                await enqueue_handoff(doc["id"], "route", signature)
            except (httpx.HTTPError, GoogleAuthError, KeyError, ValueError, OSError):
                logger.warning("Telephone route queue unavailable; completing the saved case inline.")
            else:
                return await self.store.update(doc["id"], lambda row: row.update(_phoneRouteTask=signature))
        return await super()._after_input(doc, True)

    async def close_phone(self, doc: Doc) -> Doc:
        if not os.getenv("VYLKOR_FCR_TASK_QUEUE"):
            return await self.end_voice(doc["id"])
        # Create the deduplicated task before marking the line closed. An early worker retries
        # until the same session has committed its disconnect, even if this request is interrupted.
        try:
            await enqueue_handoff(doc["id"], "close", "final")
        except (httpx.HTTPError, GoogleAuthError, KeyError, ValueError, OSError):
            logger.warning("Telephone close queue unavailable; completing the saved case inline.")
            return await self.end_voice(doc["id"])
        return await self.end_voice(doc["id"], queued_phone_close=True)

    async def _final_confirmation(self, sid: str) -> Doc:
        state = await self.store.get(sid)
        if (os.getenv("VYLKOR_FCR_TASK_QUEUE") and state.get("_fixed") is True
                and state.get("customerUid") and not state.get("_phoneEnded")):
            try:
                await enqueue_handoff(sid, "resolution", "confirmed")
                return state
            except (httpx.HTTPError, GoogleAuthError, KeyError, ValueError, OSError):
                logger.warning("Telephone resolution queue unavailable; completing the saved case inline.")
        return await super()._final_confirmation(sid)

    async def _notify(self, channel: str, doc: Doc) -> Doc:
        # The service journal persists outcomes, including ambiguous writes requiring review.
        async with asyncio.timeout(16):
            return await super()._notify(channel, doc)

    async def _run_provider(self, sid: str, name: str, args: Doc, doc: Doc) -> Doc:
        if name == "sync_zendesk_booking":
            # Keep optional ticket binding from consuming the entire voice response budget.
            async with asyncio.timeout(4):
                return await super()._run_provider(sid, name, args, doc)
        if name not in {"book_dispatch", "publish_visit_reference", "append_ledger", "create_service_document",
                        "send_receipt", "send_dispatch", "get_warranty", "search_sop"}:
            return await super()._run_provider(sid, name, args, doc)
        if not is_connected(doc):
            raise ToolError("Live providers are unavailable.")
        clean = validated(name, args, sid)
        data = await LiveTools(phone_http(), sid, doc).execute(name, clean)
        provider = TOOLS[name]["provider"]
        return normalized(name, {**data, "mode":"live", "provider":provider,
                          "receiptId":fingerprint(sid, name, clean)[:20]}, "live", provider)

    async def _book(self, sid: str, args: Doc, mode: str) -> Doc:
        result = await super()._book(sid, args, mode)
        if result.get("paperworkPending"):
            doc = await self.store.get(sid)
            if (doc.get("_visitWork") or {}).get("state") == "enqueue_pending":
                # A timeout can follow a successful enqueue. Reuse the same Cloud Task name.
                await self._queue_visit_paperwork(doc)
                doc = await self.store.get(sid)
                if (doc.get("_visitWork") or {}).get("state") == "enqueue_pending":
                    result["workspaceStatus"] = "enqueue_pending"
        return result

    async def _visit_companions(self, sid: str, args: Doc, tid: str, *, queued: bool) -> list[Doc]:
        if queued or not os.getenv("VYLKOR_FCR_TASK_QUEUE"):
            return await super()._visit_companions(sid, args, tid, queued=queued)
        details = {"slot":args["slot"], "ticketId":tid}
        async def step(name: str) -> Doc:
            try:
                return await self.invoke(sid, name, details, call_id="visit-paperwork-" + name, _within_booking=True)
            except Exception as exc:
                return {"name":name, "success":False, "status":"error", "timestamp":now(), "error":safe_failure(exc, True)}
        # A healthy Zendesk thread binds the support CC to the original ticket. Memoized writes
        # are reused by the durable paperwork worker; optional exports cannot block this email.
        parts = [await step("sync_zendesk_booking")] if zendesk_enabled() else []
        parts.append(await step("send_receipt"))
        return parts

    def _visit_result(self, sid: str, args: Doc, mode: str, ticket: Doc, booking: Doc, parts: list[Doc], elapsed: int) -> Doc:
        result = super()._visit_result(sid, args, mode, ticket, booking, parts, elapsed)
        if (os.getenv("VYLKOR_FCR_TASK_QUEUE") and result.get("bookingVerified") and
                not any(part["name"] == "append_ledger" for part in parts)):
            result.update(paperworkPending=True, workspaceStatus="pending")
        return result
