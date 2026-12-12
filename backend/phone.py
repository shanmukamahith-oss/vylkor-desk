"""Server-authenticated Google CX caller context and account-bound service tools."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import httpx
import os
import re
import secrets
import time
import unicodedata
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request, Response
from google.auth.exceptions import GoogleAuthError

from vylkor_mcp.common import IST

from .fcr_receipts import enqueue
from .callbacks import execute_voice_callback, due_for_phone
from .field_data import settings
from vylkor_mcp.phone_numbers import canonical_phone, public_phones
from .call_menu import TARGETS, conference_request, forwarding_phone, selected_option
from .text_intent import callback_requested, confirmed, requested_callback_slot, visit_slot
from .voice_language import language as caller_language
from .customer_auth import identity_from_connection, is_supervisor, mac, opened, read
from .service import Desk, DeskError, line, new_call_document
from .storage import Doc, FirestoreStore, MemoryStore, Store, now

E164 = re.compile(r"\+[1-9]\d{7,14}", re.ASCII)
SESSION_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,260}", re.ASCII)
CODE = re.compile(r"\d{6}", re.ASCII)
REDACT_CODE = re.compile(r"(?<!\d)(?:\d[ -]?){5}\d(?!\d)")
CODE_CONTEXT = re.compile(r"code|digits|\bpin\b|verification|otp|कोड|குறியீடு|கோடு", re.I)
MONEY_CONTEXT = re.compile(r"refund|rupees?|रुप|ரூபாய்|₹|Rs\.?\s*\d", re.I)
KEYPAD = re.compile(r"<context>user pressed ([0-9*#]+) on keypad\.</context>", re.I)
CALL_WINDOW = 2 * 3600


# Match the entire utterance so "thanks, but my AC still leaks" stays on the line.
CLOSING_PART = re.compile(
    r"(?:thank(?:s| you)(?: (?:so|very) much)?(?: for (?:the |your )?(?:help|assistance|support|time))?"
    r"|(?:i |we )?(?:really )?appreciate (?:it|(?:your |the )?(?:help|support))"
    r"|that(?:'s| is|s) all(?: (?:i need|for (?:today|now)))?|nothing else(?: (?:today|thanks))?"
    r"|i(?:'m| am) (?:all set|done)|no (?:more (?:questions|help)|thanks)|all (?:set|done)"
    r"|good ?bye|bye(?: bye)?|have a (?:good|nice|wonderful) day|take care"
    r"|(?:please )?(?:end (?:the|this|my) call|hang up|disconnect(?: (?:the|this) call)?)"
    r"|dhanya[wv]a+d|shukriya|alvida|namaste ji bye|nandri|nanri|vanakkam bye"
    r"|dhanyavadalu|dhanyavaadaalu|dhanyavaadagalu|nanni|ధన్యవాదాలు|ధన్యవాదములు|ಧನ್ಯವಾದಗಳು|നന്ദി|ধন্যবাদ"
    r"|धन्यवाद|शुक्रिया|अलविदा|बस इतना ही|நன்றி|மிக்க நன்றி|அவ்வளவுதான்)"
)
COMPLAINT_REQUEST = re.compile(
    r"\b(?:open|create|file|raise|log|register|lodge|record|submit|make)\b.{0,38}\b(?:ticket|complaint|case)\b"
    r"|\b(?:ticket|complaint) (?:register|open|file|pannu|karo|kar do)\b|शिकायत.{0,18}दर्ज|புகார்.{0,18}பதிவு", re.I
)
DECLINE_COMPLAINT = re.compile(r"\b(?:not|no need|never|don['’]?t|do not|without|cancel)\b.{0,25}\b(?:open|creat|rais|fil|log|register|lodge|ticket|complaint)", re.I)
COMPLAINT_INFORMATION = re.compile(r"\b(?:how|when|why|where|whether|what happens if|tell me (?:about|if))\b.{0,55}\b(?:open|create|raise|file|log|register|lodge|submit|ticket|complaint)\b", re.I)


def finished_caller(utterance: str) -> bool:
    words = unicodedata.normalize("NFKC", utterance).casefold().replace("’", "'")
    words = " ".join("".join(c if c.isalnum() or c == "'" or unicodedata.category(c).startswith("M") else " "
                             for c in words).split())
    words = re.sub(r"^(?:okay |ok |alright |no (?=nothing else|thank))+", "", words)
    match = CLOSING_PART.match(words)
    while match:
        words = words[match.end():].strip()
        if not words:
            return True
        words = words.removeprefix("and ").strip()
        match = CLOSING_PART.match(words)
    return False


def closing_words(utterance: str, state: Doc) -> str:
    emailed = any(a.get("tool") == "send_receipt" and a.get("success") for a in state.get("actions", []))
    if re.search(r"dhanyava+a?da+lu|[\u0c00-\u0c7f]", utterance, re.I):
        return "విల్కర్ డెస్క్‌కు కాల్ చేసినందుకు ధన్యవాదాలు. మీ రోజు బాగుండాలి!"
    if re.search(r"dhanyavaadagalu|[\u0c80-\u0cff]", utterance, re.I):
        return "ವಿಲ್ಕರ್ ಡೆಸ್ಕ್‌ಗೆ ಕರೆ ಮಾಡಿದ್ದಕ್ಕಾಗಿ ಧನ್ಯವಾದಗಳು. ಶುಭ ದಿನ!"
    if re.search(r"dhany|shukriya|alvida|[\u0900-\u097f]", utterance, re.I):
        return "Vylkor Desk se sampark karne ke liye dhanyavaad. Aapka din shubh ho, alvida!"
    if re.search(r"nandri|nanri|[\u0b80-\u0bff]", utterance, re.I):
        return "Vylkor Desk-ai thodarbu kondadharku nandri. Ungal naal inidhaaga amaiyattum, vanakkam!"
    receipt = " Your visit details are in your confirmation email." if emailed else ""
    return "Thank you for contacting Vylkor Desk!" + receipt + " Have a wonderful day. Goodbye!"


def phone_confirmation(case: Doc, transcript: list[Doc]) -> str:
    sample = " ".join(str(t["text"]) for t in transcript[-6:] if t["speaker"] == "caller").casefold()
    ref, team = case["reference"], case["route"]
    if re.search(r"chahiye|mujhe|[\u0900-\u097f]", sample):
        return f"Aapko hui pareshani ke liye maaf kijiye. Aapka case {ref} {team} ke paas hai. Kya main aur madad kar sakta hoon?"
    if re.search(r"venum|enakku|[\u0b80-\u0bff]", sample):
        return f"Ungalukku erpatta siramathukku mannikkavum. Ungal case {ref}, {team} kuzhuvidam ulladhu. Veru udhavi venduma?"
    return f"I’m sorry for the trouble. Your case {ref} is with the {team}. Is there anything else I can help you with today?"


def private_transcript(text: str, prompt: str = "") -> str:
    # A six-digit refund still needs the same deterministic routing as it does on the web.
    def protect(match: re.Match[str]) -> str:
        left = text[: match.start()].rsplit(",", 1)[-1][-36:]
        right = text[match.end() :].split(",", 1)[0][:12]
        if CODE_CONTEXT.search(left):
            return "[private digits]"
        return match.group() if MONEY_CONTEXT.search(left + right) else "[private digits]"

    text = REDACT_CODE.sub(protect, text.strip())
    if CODE_CONTEXT.search(prompt + " " + text):
        digits = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
        text = re.sub(
            r"\b(?:" + digits + r"[ ,.-]+){5}" + digits + r"\b", "[private digits]", text, flags=re.I
        )
    return text


def phone_ani(value: str) -> str:
    return canonical_phone(value)


async def find_profile(store: Store, phone: str) -> Doc:
    if not phone:
        return {}
    if isinstance(store, FirestoreStore):
        from google.cloud.firestore_v1.base_query import FieldFilter
        query = store.client.collection("users").where(filter=FieldFilter("phone", "==", phone)).limit(2)
        rows = await asyncio.to_thread(lambda: [doc.to_dict() or {} for doc in query.stream()])
    elif isinstance(store, MemoryStore):
        rows = [
            row
            for (collection, _), row in store.resources.items()
            if collection == "users" and row.get("phone") == phone
        ]
    else:
        raise DeskError("Customer profiles unavailable.", 503)
    return rows[0] if len(rows) == 1 else {}


def phone_router(desk: Desk) -> APIRouter:
    router = APIRouter()

    @router.post("/internal/phone-handoff/{phase}", include_in_schema=False)
    async def resume_handoff(phase: str, request: Request) -> Response:
        authorization = request.headers.get("Authorization", "")
        sid = opened("phone-handoff-" + phase, authorization[7:]) if authorization.startswith("Bearer ") else ""
        if phase not in {"route", "close"} or not re.fullmatch(r"[0-9a-f]{32}", sid):
            raise HTTPException(403, "A signed telephone task is required.")
        await desk.flush_phone_handoff(sid, closing=phase == "close")
        return Response(status_code=204)

    @router.get("/api/phone")
    async def hotline() -> Doc:
        return {**public_phones(), "indiaTransferAvailable": all(forwarding_phone(t).startswith("+91") for t in TARGETS.values())}

    @router.post("/api/me/phone-code")
    async def issue(request: Request) -> Doc:
        who = await identity_from_connection(request, desk.store)
        profile = await read(desk.store, "users", who["uid"])
        phone = phone_ani(str(profile.get("phone", "")))
        if not phone:
            raise HTTPException(409, "Save your service phone number before verifying a telephone call.")
        digits = f"{secrets.randbelow(1_000_000):06d}"
        expires = int(time.time()) + 300

        def remember(row: Doc) -> None:
            row.pop("boundSession", None)
            row.update(
                digest=mac("phone-code", who["uid"] + "|" + phone + "|" + digits),
                expires=expires,
                attempts=0,
                used=False,
            )

        await desk.store.resource("vylkor_phone_codes", who["uid"], remember)
        return {"code": digits, "expiresInSeconds": 300, "phoneEnding": phone[-4:]}

    @router.get("/api/supervisor/phone-calls")
    async def activity(request: Request) -> Doc:
        who = await identity_from_connection(request, desk.store)
        if not is_supervisor(who):
            raise HTTPException(403, "Supervisor access required.")
        store = desk.store
        rows: list[Doc]
        if isinstance(store, FirestoreStore):
            from google.cloud import firestore
            q = (
                store.client.collection("vylkor_phone_activity")
                .order_by("updatedAt", direction=firestore.Query.DESCENDING)
                .limit(12)
            )
            rows = await asyncio.to_thread(lambda: [r.to_dict() or {} for r in q.stream()])
        elif isinstance(store, MemoryStore):
            rows = sorted(
                [v for (c, _), v in store.resources.items() if c == "vylkor_phone_activity"],
                key=lambda r: str(r["updatedAt"]),
                reverse=True,
            )[:12]
        else:
            raise HTTPException(503, "Phone activity storage unavailable.")
        return {"calls": rows}

    return router


class PhoneCall:
    def __init__(self, desk: Desk, call: str, ani: str, turn: str):
        if not SESSION_ID.fullmatch(call):
            raise DeskError("A telephone platform session is required.", 403)
        if turn and not re.fullmatch(r"[0-9]{1,10}", turn):
            raise DeskError("Invalid telephone turn index.", 422)
        self.desk = desk
        self.ani = phone_ani(ani)
        self.sid = hashlib.sha256(mac("cx-session", call).encode()).hexdigest()[:32]
        self.ani_key = mac("cx-ani", self.ani)
        self.turn = turn

    def check_origin(self, doc: Doc) -> None:
        if doc.get("_phoneAni") != self.ani_key or doc.get("sourceChannel") != "google-cx":
            raise DeskError("Telephone session unavailable.", 403)

    async def start(self) -> Doc:
        store = self.desk.store

        def check(doc: Doc) -> Doc:
            self.check_origin(doc)
            if (
                doc.get("_phoneEnded")
                or doc["status"] in {"resolved", "completed"}
                or time.time() - int(doc.get("_phoneStarted", 0)) > CALL_WINDOW
            ):
                raise DeskError("The telephone session is no longer active.", 403)
            return doc

        try:
            return check(await store.get(self.sid))
        except KeyError:
            pass
        doc = new_call_document(self.sid, "AUTO", {}, [], store.name, secrets.token_urlsafe(32))
        doc.update(_refundThreshold=(await settings(store))["refundThreshold"], sourceChannel="google-cx", _phoneAni=self.ani_key, _phoneStarted=int(time.time()))
        if isinstance(store, MemoryStore):
            if self.sid not in store.docs:
                await store.create(doc)
            return check(await store.get(self.sid))
        if not isinstance(store, FirestoreStore):
            raise DeskError("Telephone call storage unavailable.", 503)
        from google.cloud import firestore
        today = datetime.now(UTC).date().isoformat()
        session = store.sessions.document(self.sid)
        usage = store.client.collection("vylkor_customer_usage").document(today)
        limit = max(0, min(24, int(os.getenv("VYLKOR_CALLS_PER_DAY", "24"))))

        def reserve(tx: Any) -> Doc:
            existing = session.get(transaction=tx)
            if existing.exists:
                return check(dict(existing.to_dict() or {}))
            count = int((usage.get(transaction=tx).to_dict() or {}).get("started", 0))
            if count >= limit:
                raise DeskError("The service allowance renews at 00:00 UTC.", 429)
            tx.set(usage, {"day": today, "started": count + 1}, merge=True)
            tx.create(session, doc)
            return doc

        return cast(
            Doc, await asyncio.to_thread(firestore.transactional(reserve), store.client.transaction())
        )

    async def lookup(self, verification_code: str) -> Doc:
        doc = await self.start()
        if doc.get("customerUid"):
            await self.desk.reconcile_phone_pairing(self.sid)
            return await self.verified_profile_receipt(doc["customerProfile"])
        profile = await find_profile(self.desk.store, self.ani)
        owner = str(profile.get("uid", ""))
        if not owner or not CODE.fullmatch(verification_code):
            return {
                "recognized": bool(owner),
                "verified": False,
                "message": ("Please enter the six-digit code from Verify phone call in your signed-in Vylkor portal." if owner else
                            "Which email would you like to use for service? Sign in to the Vylkor portal with it, save this calling "
                            "number and your service address, then request a six-digit code. I can help you troubleshoot while you do that."),
            }
        digest = mac("phone-code", owner + "|" + self.ani + "|" + verification_code)

        def consume(row: Doc) -> None:
            if row.get("boundSession") == self.sid and hmac.compare_digest(
                str(row.get("digest", "")), digest
            ):
                return
            if (
                row.get("used")
                or int(row.get("expires", 0)) < time.time()
                or int(row.get("attempts", 0)) >= 5
            ):
                return
            row["attempts"] = int(row.get("attempts", 0)) + 1
            if hmac.compare_digest(str(row.get("digest", "")), digest):
                row.update(used=True, boundSession=self.sid)

        try:
            result = await self.desk.store.resource("vylkor_phone_codes", owner, consume)
        except KeyError:
            result = {}
        if result.get("boundSession") != self.sid or not hmac.compare_digest(
            str(result.get("digest", "")), digest
        ):
            return {"verified": False, "message": "The code was not accepted."}

        def bind(state: Doc) -> None:
            if state.get("customerUid") not in {"", owner}:
                raise DeskError("Account already paired.", 403)
            if state.get("_phoneEnded"):
                raise DeskError("Telephone session ended.", 409)
            state.update(customerUid=owner, customerProfile=profile)

        await self.desk.store.update(self.sid, bind)
        await self.desk.reconcile_phone_pairing(self.sid)
        return await self.verified_profile_receipt(profile)

    async def verified_profile_receipt(self, profile: Doc) -> Doc:
        receipt: Doc = {"recognized": True, "verified": True, "firstName": str(profile.get("name", "")).split(" ")[0]}
        if slot := await due_for_phone(self.desk, profile["uid"], self.sid):
            receipt["scheduledCallback"] = slot
        return receipt

    async def schedule_callback(self, slot: str, appliance: str, issue: str, language: str) -> Doc:
        doc = await self.start()
        caller: Doc = next((r for r in reversed(doc.get("transcript", [])) if r["speaker"] == "caller"), {})
        turn_id = "cx-" + self.turn
        if not self.turn or caller.get("id") != turn_id:
            raise DeskError("A recorded caller turn is required.", 409)
        try:
            return await execute_voice_callback(self.desk, self.sid, {"slot":slot, "appliance":appliance, "issue":issue,
                                                "language":language}, caller["text"], turn_id, language)
        except HTTPException as exc:
            raise DeskError(str(exc.detail), exc.status_code) from exc


    async def caller_turn(self, utterance: str, previous_agent_reply: str) -> Doc:
        if not self.turn:
            raise DeskError("A platform turn index is required.", 422)
        initial = await self.start()
        turn_key = "cx-" + self.turn
        keyed = KEYPAD.fullmatch(utterance.strip())
        if keyed:
            utterance = keyed[1].removesuffix("#")
        pair_code = ""
        if CODE.fullmatch(utterance) and (keyed or CODE_CONTEXT.search(previous_agent_reply)):
            pair_code = utterance
        elif CODE_CONTEXT.search(utterance):
            code = re.search(r"(?<!\d)([0-9]{6})(?!\d)", utterance)
            if code and CODE_CONTEXT.search(utterance[max(0, code.start() - 65):code.start()]):
                pair_code = code[1]
        utterance = private_transcript(utterance, previous_agent_reply)
        if not utterance:
            raise DeskError("A caller utterance is required.", 422)

        def prior(doc: Doc) -> None:
            if previous_agent_reply and not any(t["id"] == turn_key + "-agent" for t in doc["transcript"]):
                line(
                    doc,
                    "agent",
                    private_transcript(previous_agent_reply),
                    turn_key + "-agent",
                )

        if previous_agent_reply:
            await self.desk.store.update(self.sid, prior)
        # Google also wraps keypad sequences as text in model callbacks. Give only a single
        # complete digit menu semantics; the six-digit account challenge stays independent.
        digit = re.fullmatch(r"(?:<dtmf>|DTMF[: ]+)?([1-7])#?(?:</dtmf>)?", utterance, re.I)
        selection = selected_option(digit[1] if digit else utterance,
                                    offered=bool((initial.get("handoffOffer") or {}).get("active")))
        if selection in TARGETS and self.ani:
            await self.desk.store.update(self.sid, lambda doc: doc.update(_phoneCallback=self.ani))
        queue = os.getenv("VYLKOR_FCR_TASK_QUEUE", "") if isinstance(self.desk.store, FirestoreStore) else ""
        if digit:
            state = await self.desk.select_menu(self.sid, digit[1], turn_id=turn_key, wait_dispatch=not queue)
        else:
            state = await self.desk.input_text(self.sid, utterance, turn_key, wait_dispatch=not queue)
        result = self.handoff_view(state)
        preferred = caller_language(str(initial.get("dialect", "AUTO")), utterance, initial.get("_phoneLanguage"))
        if preferred != initial.get("_phoneLanguage"):
            await self.desk.store.update(self.sid, lambda doc: doc.update(_phoneLanguage=preferred))
        if pair_code:
            pairing = await self.lookup(pair_code)
            result.update(pairing=True, verifiedAccount=pairing.get("verified", False),
                          firstName=pairing.get("firstName", ""), pairingMessage=pairing.get("message", ""))
            if pairing.get("scheduledCallback"):
                result["scheduledCallback"] = pairing["scheduledCallback"]
        if selection and selection != "continue":
            result["selectedOption"] = selection
        result["offerHumanChoice"] = bool((state.get("handoffOffer") or {}).get("active"))
        if conference_request(utterance):
            result["conferenceUnavailable"] = True
        target = TARGETS.get(selection, "")
        risk = (state.get("escalation") or {}).get("reason")
        if not target and risk in {"HIGH_VALUE_REFUND", "SAFETY_HAZARD"} and not initial.get("forwarding"):
            state = await self.desk.request_forward(self.sid, "supervisor", turn_id=turn_key + "-risk-transfer", wait_dispatch=not queue)
            result.update(self.handoff_view(state), offerHumanChoice=False)
            target = "supervisor"
        if queue and state.get("escalation") and not initial.get("_phoneDispatchQueued"):
            try:
                await enqueue(self.sid, queue, phone_phase="route")
                await self.desk.store.update(self.sid, lambda row: row.update(_phoneDispatchQueued=True))
            except (GoogleAuthError, httpx.HTTPError, ValueError):
                await self.desk.flush_phone_handoff(self.sid)
        if target and (state.get("forwarding") or {}).get("target") == target:
            def authorize_transfer(doc: Doc) -> None:
                doc["_phoneForwardConsent"] = {"turn": self.turn, "target": target}
            await self.desk.store.update(self.sid, authorize_transfer)
            result["prepareTransfer"] = target
        previous_case = initial.get("escalation") or {}
        if (result.get("queue") and previous_case.get("route") == result["queue"]
                and not any(t["id"] == turn_key for t in initial["transcript"])):
            result.pop("confirmation", None)
        local_now = datetime.now(IST)
        result["serviceTimeIST"] = local_now.isoformat(timespec="minutes")
        if slot := visit_slot(utterance, local_now.date()):
            result["requestedSlotIST"] = slot
        if state.get("customerUid") and state["status"] not in {"completed", "resolved", "supervisor", "escalated"}:
            callers = [r for r in state["transcript"] if r["speaker"] == "caller"][-8:]
            if (callers and callers[-1]["id"] == turn_key and any(callback_requested(r["text"]) for r in callers)
                    and requested_callback_slot(utterance, datetime.fromisoformat(callers[-1]["time"]))):
                try:
                    receipt = await execute_voice_callback(self.desk, self.sid, {}, utterance, turn_key, preferred)
                    result["callbackReceipt"] = {k: receipt[k] for k in ("id", "status", "slot", "localDate", "localTime", "localDay", "emailSent", "emailStatus", "delivery")}
                except HTTPException as exc:
                    result["callbackError"] = str(exc.detail)
        if finished_caller(utterance):
            ended = await self.desk.end_voice(self.sid)
            result.update(endRequested=True, farewell=closing_words(utterance, ended))
        return result

    @staticmethod
    def handoff_view(state: Doc) -> Doc:
        case = state.get("escalation") or {}
        result: Doc = {"status": state["status"], "verifiedAccount": bool(state.get("customerUid"))}
        if case:
            result.update(
                reference=case.get("reference"),
                queue=case.get("route"),
                routing=case.get("routingStatus"),
                confirmation=phone_confirmation(case, state["transcript"]),
                supervisorAlertAccepted=case.get("alertAccepted"),
                callerConnected=case.get("callerConnected", True),
            )
        return result

    async def prepare_transfer(self) -> Doc:
        """Finalize the service leg before asking GTP to bridge an explicit, recorded choice."""
        doc = await self.desk.store.get(self.sid)
        self.check_origin(doc)
        consent = doc.get("_phoneForwardConsent") or {}
        target = consent.get("target", "")
        if (not self.turn or consent.get("turn") != self.turn or target not in TARGETS.values()
                or (doc.get("forwarding") or {}).get("target") != target):
            raise DeskError("Please choose the technical specialist or supervisor before transferring.", 409)
        number = forwarding_phone(target)
        # GTP ends the virtual-agent leg on transfer. Queue the case and read out the
        # backup number before leaving that leg, as no failed-bridge callback is guaranteed.
        forwarding = doc.get("forwarding") or {}
        role = "Technical Specialist" if target == "specialist" else "Supervisor"
        reference = str(forwarding.get("ticketId") or (doc.get("escalation") or {}).get("reference") or "")
        ticket = " Your service reference is " + reference + "." if reference else ""
        callback = bool(self.ani or (doc.get("customerProfile") or {}).get("phone"))
        queued_close = False
        if doc.get("_phoneDispatchQueued") and number:
            try:
                await enqueue(self.sid, os.environ["VYLKOR_FCR_TASK_QUEUE"], phone_phase="close")
                queued_close = True
            except (GoogleAuthError, httpx.HTTPError, ValueError):
                pass
        if callback:
            await self.desk.note_transfer(self.sid, target, "callback_requested", wait_dispatch=not queued_close)
        if not number:
            return {"transferStatus": "callback_requested" if callback else "console_handoff", "confirmation":
                    "The direct line is unavailable. Your handoff is in our service console." + ticket +
                    (" We have your callback number." if callback else " You can stay on the line while we follow up.")}
        await self.desk.note_transfer(self.sid, target, "transfer_requested")
        await self.desk.end_voice(self.sid, queued_phone_close=queued_close)
        return {"transferStatus":"transfer_requested", "target":target, "destination":number,
                "reference":reference, "confirmation":"Native transfer requested."}


    async def handoff(self) -> Doc:
        try:
            state = await self.desk.store.get(self.sid)
        except KeyError:
            return {"status": "no_call"}
        self.check_origin(state)
        return self.handoff_view(state)

    async def end(self) -> Doc:
        try:
            state = await self.desk.store.get(self.sid)
        except KeyError:
            return {"status": "no_call"}
        self.check_origin(state)
        if state.get("_phoneEnded"):
            return self.handoff_view(state)
        return self.handoff_view(await self.desk.end_voice(self.sid))

    async def action(self, name: str, args: Doc) -> Doc:
        doc = await self.start()
        if name != "escalate_to_supervisor" and not doc.get("customerUid"):
            raise DeskError("Verify this caller using the signed-in portal code first.", 403)
        if not self.turn or not any(
            t["speaker"] == "caller" and t["id"] == "cx-" + self.turn for t in doc["transcript"]
        ):
            raise DeskError("Record the current caller turn before using service tools.", 409)
        if name == "escalate_to_supervisor":
            # Real caller risk or an explicit target is already routed by caller_turn.
            # An inferred tool argument alone must not generate a second or unsolicited alert.
            if not doc.get("escalation"):
                raise DeskError("Ask the caller whether they want a technical specialist or a supervisor.", 422)
            case = doc["escalation"]
            return {
                "reference": case["reference"],
                "queue": case["route"],
                "routing": case["routingStatus"],
                "confirmation": phone_confirmation(case, doc["transcript"]),
            }
        current_turn = next(t for t in doc["transcript"] if t["id"] == "cx-" + self.turn and t["speaker"] == "caller")
        if name == "book_service_visit":
            return await self.desk.book_requested_visit(self.sid, args, current_turn["id"], current_turn["text"])
        if name == "prepare_service_visit":
            requested = visit_slot(current_turn["text"], datetime.now(IST).date())
            if requested:
                args = {**args, "slot": requested}
        elif name == "create_ticket":
            latest = current_turn["text"]
            previous = next((t["text"] for t in reversed(doc["transcript"]) if t["speaker"] == "agent"), "")
            explicit = COMPLAINT_REQUEST.search(latest) or (confirmed(latest) and "?" in previous and
                                                            COMPLAINT_REQUEST.search(previous))
            if not explicit or DECLINE_COMPLAINT.search(latest) or COMPLAINT_INFORMATION.search(latest):
                raise DeskError("Ask whether the caller would like a complaint opened and wait for their agreement.", 422)
        result = await self.desk.invoke(self.sid, name, args, call_id="cx-" + self.turn + "-" + name)
        return {
            k: result[k]
            for k in (
                "success",
                "status",
                "externalId",
                "confirmation",
                "spokenConfirmation",
                "ticketId",
                "slot",
                "bookingVerified",
                "zendeskId",
                "zendeskTicketId",
                "zendeskUrl",
                "sourceMode",
                "telemetry",
                "data",
                "error",
            )
            if k in result
        }

    async def activity(self, tool: str, status: str, result: Doc) -> None:
        entry = {
            "tool": tool,
            "status": status,
            "reference": result.get("reference") or result.get("externalId"),
            "turn": self.turn,
        }

        def stamp(row: Doc) -> None:
            events = row.get("events", [])
            if not events or events[-1] != entry:
                events = [*events[-11:], entry]
            row.update(callReference=self.sid[:10], updatedAt=now(), events=events)

        await self.desk.store.resource("vylkor_phone_activity", self.sid, stamp)
