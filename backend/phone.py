"""Server-authenticated Google CX caller context and account-bound service tools."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import secrets
import time
import unicodedata
from datetime import UTC, date, datetime
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request, Response

from vylkor_mcp.common import IST

from .callbacks import execute_voice_callback, due_for_phone
from .phone_periods import requested_daypart
from .phone_runtime import PhoneDesk, availability_date, phone_lifespan, preview_visit_slots
from .field_data import settings
from .guardrails import priority_declined, priority_kind
from .operations import active_priority_followup
from .voice_facts import error_reason, voice_facts
from vylkor_mcp.phone_numbers import canonical_phone, public_phones
from .call_menu import TARGETS, conference_request, selected_option
from .text_intent import callback_requested, requested_callback_slot, visit_slot
from .voice_language import language as caller_language
from .customer_auth import identity_from_connection, is_supervisor, mac, opened, read
from .service import Desk, DeskError, line, new_call_document
from .storage import Doc, FirestoreStore, MemoryStore, Store, now

SESSION_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,260}", re.ASCII)
CODE = re.compile(r"\d{6}", re.ASCII)
REDACT_CODE = re.compile(r"(?<!\d)(?:\d[ -]?){5}\d(?!\d)")
CODE_CONTEXT = re.compile(r"code|digits|\bpin\b|verification|otp|कोड|குறியீடு|கோடு", re.I)
MONEY_CONTEXT = re.compile(r"refund|rupees?|रुप|ரூபாய்|₹|Rs\.?\s*\d", re.I)
KEYPAD = re.compile(r"<context>user pressed ([0-9*#]+) on keypad\.</context>", re.I)
# CES can append speech-interruption information to the raw customer text. Never
# let a quotation from the agent become a customer instruction, even if truncated.
_CES_SIDEBAND = re.compile(r"<context>\s*agent speaking was interrupted\b.*?(?:</context>|$)", re.I | re.S)
CALL_WINDOW = 2 * 3600


# Match the entire utterance so "thanks, but my AC still leaks" stays on the line.
CLOSING_PART = re.compile(
    r"(?:thank(?:s| you)(?: (?:so|very) much)?(?: for (?:the |your )?(?:help|assistance|support|time))?"
    r"|(?:i |we )?(?:really )?appreciate (?:it|(?:your |the )?(?:help|support))"
    r"|that(?:'s| is|s) all(?: (?:i need|for (?:today|now)))?|nothing else(?: (?:today|thanks))?"
    r"|(?:i have )?no (?:further|more) questions(?: for (?:now|today))?"
    r"|i(?:'m| am) (?:all set|done)|no (?:more help|thanks)|all (?:set|done)"
    r"|good ?bye|bye(?: bye)?|have a (?:good|nice|wonderful) day|take care"
    r"|(?:please )?(?:end (?:the|this|my) call|hang up|disconnect(?: (?:the|this) call)?)"
    r"|dhanya[wv]a+d|shukriya|alvida|namaste ji bye|nandri|nanri|vanakkam bye"
    r"|dhanyavadalu|dhanyavaadaalu|dhanyavaadagalu|nanni|ధన్యవాదాలు|ధన్యవాదములు|ಧನ್ಯವಾದಗಳು|നന്ദി|ধন্যবাদ"
    r"|धन्यवाद|शुक्रिया|अलविदा|बस इतना ही|நன்றி|மிக்க நன்றி|அவ்வளவுதான்)"
)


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
    lang = state.get("_phoneLanguage")
    if re.search(r"dhanyava+a?da+lu|[\u0c00-\u0c7f]", utterance, re.I) or lang == "te":
        return "విల్కర్ డెస్క్‌కు కాల్ చేసినందుకు ధన్యవాదాలు. మీ రోజు బాగుండాలి!"
    if re.search(r"dhanyavaadagalu|[\u0c80-\u0cff]", utterance, re.I) or lang == "kn":
        return "ವಿಲ್ಕರ್ ಡೆಸ್ಕ್‌ಗೆ ಕರೆ ಮಾಡಿದ್ದಕ್ಕಾಗಿ ಧನ್ಯವಾದಗಳು. ಶುಭ ದಿನ!"
    if re.search(r"dhany|shukriya|alvida|[\u0900-\u097f]", utterance, re.I) or lang == "hi":
        return "विल्कर डेस्क से संपर्क करने के लिए धन्यवाद। आपका दिन शुभ हो!"
    if re.search(r"nandri|nanri|[\u0b80-\u0bff]", utterance, re.I) or lang == "ta":
        return "வில்கர் சேவை மையத்தைத் தொடர்புகொண்டதற்கு நன்றி. இனிய நாளாக அமையட்டும்!"
    receipt = " Your visit details are in your confirmation email." if emailed else ""
    return "Thank you for contacting Vylkor Desk!" + receipt + " Have a wonderful day. Goodbye!"


def private_transcript(text: str, prompt: str = "") -> str:
    text = text.strip()
    service_dates = []
    for candidate in re.finditer(r"(?<!\d)20\d{2}-\d{2}-\d{2}(?!\d)", text):
        try:
            date.fromisoformat(candidate[0])
        except ValueError:
            continue
        service_dates.append(candidate.span())

    # Preserve valid ISO service dates and money, while keeping pairing challenges private.
    def protect(match: re.Match[str]) -> str:
        left = text[: match.start()].rsplit(",", 1)[-1][-36:]
        right = text[match.end() :].split(",", 1)[0][:12]
        if CODE_CONTEXT.search(left):
            return "[private digits]"
        if any(start <= match.start() and match.end() <= end for start, end in service_dates):
            return match.group()
        return match.group() if MONEY_CONTEXT.search(left + right) else "[private digits]"

    text = REDACT_CODE.sub(protect, text)
    if CODE_CONTEXT.search(prompt + " " + text):
        digits = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
        text = re.sub(
            r"\b(?:" + digits + r"[ ,.-]+){5}" + digits + r"\b", "[private digits]", text, flags=re.I
        )
    return text


def phone_ani(value: str) -> str:
    return canonical_phone(value)


async def find_profile(store: Store, phone: str, email: str = "") -> Doc:
    number = canonical_phone(phone)
    if not number:
        return {}
    forms = {number, number[1:], "00" + number[1:]}
    if re.fullmatch(r"\+91[6-9][0-9]{9}", number):
        forms.add(number[3:])
    if isinstance(store, FirestoreStore):
        from google.cloud.firestore_v1.base_query import FieldFilter
        query = store.client.collection("users").where(filter=FieldFilter("phone", "in", sorted(forms))).limit(16)
        rows = await asyncio.to_thread(lambda: [doc.to_dict() or {} for doc in query.stream()])
    elif isinstance(store, MemoryStore):
        rows = [row for (collection, _), row in store.resources.items()
                if collection == "users" and row.get("phone") in forms]
    else:
        raise DeskError("Customer profiles unavailable.", 503)
    if len(rows) >= 16:
        return {}
    candidates = [row for row in rows if not row.get("phoneOnly") and row.get("uid")
                  and (not email or str(row.get("email", "")).casefold() == email.casefold())]
    return {**candidates[0], "phone": number} if len(candidates) == 1 else {}


def phone_router(desk: Desk) -> APIRouter:
    router = APIRouter(lifespan=phone_lifespan)
    worker = PhoneDesk(desk.store)

    @router.post("/internal/phone-handoff/{phase}", include_in_schema=False)
    async def resume_handoff(phase: str, request: Request) -> Response:
        authorization = request.headers.get("Authorization", "")
        sid = opened("phone-handoff-" + phase, authorization[7:]) if authorization.startswith("Bearer ") else ""
        if phase not in {"route", "close", "resolution"} or not re.fullmatch(r"[0-9a-f]{32}", sid):
            raise HTTPException(403, "A signed telephone task is required.")
        if phase == "resolution":
            doc = await worker.store.get(sid)
            if doc.get("sourceChannel") != "google-cx" or doc.get("_fixed") is not True:
                raise HTTPException(409, "A confirmed telephone resolution is required.")
            await Desk._final_confirmation(worker, sid)
        else:
            await worker.flush_phone_handoff(sid, closing=phase == "close")
        return Response(status_code=204)

    @router.get("/api/phone")
    async def hotline() -> Doc:
        return {**public_phones(), "urgentContactAvailable": True}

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
        guest = doc.get("customerProfile", {}).get("phoneOnly") and doc.get("customerUid")
        from .phone_identity import accepted_mail_code
        link_guest = bool(guest and CODE.fullmatch(verification_code) and not accepted_mail_code(self, doc, verification_code))
        if link_guest and any(doc.get(k) for k in ("actions", "escalation", "_specialistCase", "_visitOffer", "_scheduledCallback")):
            return {"verified": True, "portalLinked": False, "status": "use_signed_in_portal_for_callback"}
        if doc.get("customerUid") and not link_guest:
            if any((case := doc.get(key)) and (not case.get("customerUid") or case.get("routingStatus") == "pending")
                   for key in ("escalation", "_specialistCase")):
                await self.desk.reconcile_phone_pairing(self.sid)
            return await self.verified_profile_receipt(doc["customerProfile"])
        if CODE.fullmatch(verification_code) and doc.get("_phoneContact", {}).get("expires", 0) > time.time():
            from .phone_identity import confirm_contact
            return await confirm_contact(self, verification_code)
        profile = await find_profile(self.desk.store, self.ani,
                                     str(doc["customerProfile"]["email"]) if link_guest else "")
        owner = str(profile.get("uid", ""))
        if not owner or not CODE.fullmatch(verification_code):
            return {
                "recognized": bool(owner),
                "verified": False,
                "nextAction": "offer_email_or_portal_code" if owner else "ask_caller_email",
                "verificationMethods": ["email_code", "portal_code"] if owner else ["email_code"],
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

        from .phone_identity import bind
        return await bind(self, profile, portal_guest=str(guest) if link_guest else "")

    async def verified_profile_receipt(self, profile: Doc) -> Doc:
        receipt: Doc = {"recognized": True, "verified": True, "firstName": str(profile.get("name", "")).split(" ")[0]}
        if slot := await due_for_phone(self.desk, profile["uid"], self.sid):
            receipt["scheduledCallback"] = slot
        return receipt

    async def schedule_callback(self, slot: str, appliance: str, issue: str, language: str) -> Doc:
        doc = await self.start()
        if (doc.get("customerProfile") or {}).get("phoneOnly"):
            return {"success":False, "status":"needs_input", "reasonCode":"portal_account_required"}
        caller: Doc = next((r for r in reversed(doc.get("transcript", [])) if r["speaker"] == "caller"), {})
        turn_id = "cx-" + self.turn
        if not self.turn or caller.get("id") != turn_id:
            raise DeskError("A recorded caller turn is required.", 409)
        try:
            receipt = await execute_voice_callback(self.desk, self.sid, {"slot":slot, "appliance":appliance,
                "issue":issue, "language":language}, caller["text"], turn_id, language, recorded=doc)
            return voice_facts(receipt)
        except HTTPException as exc:
            raise DeskError(str(exc.detail), exc.status_code) from exc


    async def caller_turn(self, utterance: str, previous_agent_reply: str) -> Doc:
        if not self.turn:
            raise DeskError("A platform turn index is required.", 422)
        initial = await self.start()
        turn_key = "cx-" + self.turn
        utterance = _CES_SIDEBAND.sub(" ", utterance).strip()
        keyed = KEYPAD.fullmatch(utterance)
        if keyed:
            utterance = keyed[1].removesuffix("#")
        pair_code = ""
        if CODE.fullmatch(utterance) and (keyed or CODE_CONTEXT.search(previous_agent_reply)):
            pair_code = utterance
        elif CODE_CONTEXT.search(utterance):
            code = re.search(r"(?<!\d)([0-9]{6})(?!\d)", utterance)
            if code and CODE_CONTEXT.search(utterance[max(0, code.start() - 65):code.start()]):
                pair_code = code[1]
        pending_mail = initial.get("_phoneContact", {}).get("expires", 0) > time.time()
        prompt_and_input = previous_agent_reply + " " + utterance
        postal_context = re.search(r"address|postal|post ?code|pin ?code|zip|पता|पिन|முகவரி|చిరునామా|ವಿಳಾಸ", prompt_and_input, re.I)
        if postal_context and not pending_mail and not keyed:
            pair_code = ""
        if pending_mail or (not postal_context and CODE_CONTEXT.search(prompt_and_input)):
            from .phone_identity import spoken_code
            spoken, masked = spoken_code(utterance)
            if spoken:
                pair_code, utterance = spoken, masked
        elif not pair_code:
            # Preserve a keyed proof of caller-supplied Indian postal codes without
            # placing the digits in transcripts or ever treating them as a login code.
            if postal_context:
                postal = re.findall(r"(?<!\d)[1-9][0-9]{5}(?!\d)", utterance)
                if postal:
                    hashes = [mac("phone-postal", self.sid + "|" + pin) for pin in postal[:2]]
                    await self.desk.store.update(self.sid, lambda row: row.update(_phonePostalProof=(row.get("_phonePostalProof", []) + hashes)[-8:]))
        utterance = private_transcript(utterance, previous_agent_reply)
        if not utterance:
            raise DeskError("A caller utterance is required.", 422)

        # A single contact-context transaction feeds the normal policy engine.
        digit = re.fullmatch(r"(?:<dtmf>|DTMF[: ]+)?([1-7])#?(?:</dtmf>)?", utterance, re.I)
        selection = selected_option(digit[1] if digit else utterance,
                                    offered=bool((initial.get("handoffOffer") or {}).get("active")))
        original_selection = selection
        if not selection and not digit:
            spoken = re.sub(r"[.!?,]+$", "", utterance.strip().casefold())
            if re.fullmatch(r"(?:i (?:have|need help with) (?:a |an )?)?(?:home |household )?appliances? (?:issue|problem|help)(?:[,.] .+)?", spoken):
                selection = "1"
            elif re.fullmatch(r"(?:please )?(?:track|check)(?: the status of)? (?:my |an? |the )?(?:(?:already )?registered |existing |open )(?:complaint|ticket|case)", spoken):
                selection = "2"
            elif re.fullmatch(r"(?:please |i (?:need|want) )?(?:smart (?:diagnosis|diagnostics)|device diagnosis)(?: (?:and|&) (?:a )?soft reset)?", spoken):
                selection = "4"
        preferred = caller_language(str(initial.get("dialect", "AUTO")), utterance, initial.get("_phoneLanguage"))
        add_callback = bool(selection in TARGETS and self.ani and initial.get("_phoneCallback") != self.ani)

        def prior(doc: Doc) -> None:
            if previous_agent_reply and not any(t["id"] == turn_key + "-agent" for t in doc["transcript"]):
                line(doc, "agent", private_transcript(previous_agent_reply), turn_key + "-agent")
            if add_callback:
                doc["_phoneCallback"] = self.ani
            doc["_phoneLanguage"] = preferred
            if selection and not original_selection:
                Desk._select(doc, selection)

        if previous_agent_reply or add_callback or selection != original_selection or preferred != initial.get("_phoneLanguage"):
            await self.desk.store.update(self.sid, prior)
        if digit:
            state = await self.desk.select_menu(self.sid, digit[1], turn_id=turn_key, wait_dispatch=True)
        else:
            state = await self.desk.input_text(self.sid, utterance, turn_key, wait_dispatch=True)
        target = TARGETS.get(selection, "")
        result = self.handoff_view(state, target)
        if pair_code:
            pairing = await self.lookup(pair_code)
            if pairing.get("verified"):
                state = await self.desk.store.get(self.sid)
                result = self.handoff_view(state, target)
            result.update(pairing=True, verifiedAccount=pairing.get("verified", False),
                          firstName=pairing.get("firstName", ""))
            if pairing.get("scheduledCallback"):
                result["scheduledCallback"] = pairing["scheduledCallback"]
        result["languageCode"] = preferred
        if selection and selection != "continue":
            result["selectedOption"] = selection
        result["offerHumanChoice"] = bool((state.get("handoffOffer") or {}).get("active"))
        if conference_request(utterance):
            result["conferenceUnavailable"] = True
        previous_case = Desk.priority_receipt(initial)
        result["announcePriority"] = bool(result.get("reference") and (
            target or (previous_case.get("reference"), previous_case.get("route")) !=
            (result["reference"], result.get("queue")) or (pair_code and result.get("verifiedAccount"))
        ))
        local_now = datetime.now(IST)
        result["serviceTimeIST"] = local_now.isoformat(timespec="minutes")
        current_caller: Doc = next((r for r in reversed(state["transcript"]) if r["speaker"] == "caller"), {})
        if current_caller.get("id") == turn_key and (requested := availability_date(state, current_caller)):
            result["requestedAvailabilityDate"] = requested.isoformat()
        if slot := visit_slot(utterance, local_now.date()):
            result["requestedSlotIST"] = slot
        if state.get("customerUid") and (state["status"] not in {"completed", "resolved", "supervisor", "escalated"} or active_priority_followup(state)):
            callers = [r for r in state["transcript"] if r["speaker"] == "caller"][-8:]
            if (callers and callers[-1]["id"] == turn_key and any(callback_requested(r["text"]) for r in callers)
                    and requested_callback_slot(utterance, datetime.fromisoformat(callers[-1]["time"]))):
                if (state.get("customerProfile") or {}).get("phoneOnly"):
                    result["callbackError"] = "portal_account_required"
                    return result
                try:
                    receipt = await execute_voice_callback(self.desk, self.sid, {}, utterance, turn_key, preferred, recorded=state)
                    result["callbackReceipt"] = {k: receipt[k] for k in ("id", "status", "slot", "localDate", "localTime", "localDay", "emailSent", "emailStatus", "delivery", "deliveryDetails")}
                except HTTPException as exc:
                    result["callbackError"] = error_reason(str(exc.detail))
        if finished_caller(utterance):
            ended = await self.close(state)
            result.update(endRequested=True, farewell=closing_words(utterance, ended))
        return result

    def handoff_view(self, state: Doc, target: str = "") -> Doc:
        result: Doc = {"status": state["status"], "verifiedAccount": bool(state.get("customerUid"))}
        case = Desk.priority_receipt(state, target) if state.get("escalation") else {}
        if case:
            result.update(
                reference=case.get("reference"), queue=case.get("route"), priority=case.get("priority"),
                routing=case.get("routingStatus"), zendeskTicketId=case.get("zendeskTicketId"),
                supervisorAlertAccepted=bool(case.get("alertAccepted")),
                customerAlertAccepted=bool(case.get("customerAlertAccepted")),
                callerConnected=(state.get("escalation") or {}).get("callerConnected", True),
                directContactAvailable=bool(state.get("customerUid") or self.ani),
            )
        return result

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
        return self.handoff_view(await self.close(state))

    async def close(self, state: Doc) -> Doc:
        if isinstance(self.desk, PhoneDesk):
            return await self.desk.close_phone(state)
        return await self.desk.end_voice(self.sid)

    async def action(self, name: str, args: Doc) -> Doc:
        doc = await self.start()
        if name not in {"escalate_to_supervisor", "get_available_visit_slots"} and not doc.get("customerUid"):
            raise DeskError("Verify this caller using the signed-in portal code first.", 403)
        if not self.turn or not any(
            t["speaker"] == "caller" and t["id"] == "cx-" + self.turn for t in doc["transcript"]
        ):
            raise DeskError("Record the current caller turn before using service tools.", 409)
        if name == "escalate_to_supervisor":
            # Real caller risk or an explicit target is already routed by caller_turn.
            # An inferred tool argument alone must not generate a second or unsolicited alert.
            caller_lines = [row["text"] for row in doc["transcript"] if row["speaker"] == "caller"]
            declined = priority_declined(caller_lines[-1]) and priority_kind(caller_lines, doc.get("_refundThreshold", 5000)) not in {"safety", "refund"}
            if not doc.get("escalation") or declined:
                raise DeskError("Ask the caller whether they want a technical specialist or a supervisor.", 422)
            return self.handoff_view(doc)
        current_turn = next(t for t in doc["transcript"] if t["id"] == "cx-" + self.turn and t["speaker"] == "caller")
        if name == "get_available_visit_slots":
            if not doc.get("customerUid") or requested_daypart(current_turn["text"]).label:
                return await preview_visit_slots(self.desk.store, self.sid, doc, current_turn, hold=bool(doc.get("customerUid")))
            result = await self.desk.available_visit_slots(self.sid, args["date"], current_turn["id"], current_turn["text"])
            return voice_facts(result)
        if name == "book_service_visit":
            result = await self.desk.book_requested_visit(self.sid, args, current_turn["id"], current_turn["text"])
            return {**voice_facts(result), **({"workspaceStatus":result["workspaceStatus"]} if result.get("paperworkPending") else {})}
        if name == "prepare_service_visit":
            requested = visit_slot(current_turn["text"], datetime.now(IST).date())
            if requested:
                args = {**args, "slot": requested}
        result = await self.desk.invoke(self.sid, name, args, call_id="cx-" + self.turn + "-" + name)
        return voice_facts(result)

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
