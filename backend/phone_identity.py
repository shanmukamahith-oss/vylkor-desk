"""Telephone-only mailbox verification. Caller ID locates an account; a code authorizes it."""
from __future__ import annotations

import hmac
import re
import secrets
import time
import unicodedata
from email.message import EmailMessage
from typing import TYPE_CHECKING

from vylkor_mcp.http import Gateway
from vylkor_mcp.mail import OPERATIONS_CC, mailbox, send_message
from vylkor_mcp.phone_numbers import canonical_phone

from .customer_auth import mac
from .service import DeskError
from .storage import Doc, now

if TYPE_CHECKING:
    from .phone import PhoneCall

EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,63}", re.ASCII)
TTL = 600
CODE_REQUEST = re.compile(r"code|verify|verif|otp|send|e-?mail|कोड|भेज|குறியீடு|கோடு|அனுப்|కోడ్|పంప|ಕೋಡ್|ಕಳುಹಿ|कोड|পাঠা|કોડ", re.I)


def email_mentioned(address: str, turns: str) -> bool:
    # Require a distinct address; bob@example.org must not match bob@example.org.evil.
    spoken = re.sub(r"\s+(?:at(?: the rate(?: of)?)?|ऐट|அட்|ఎట్)\s+", "@", turns.casefold())
    spoken = re.sub(r"\s+(?:dot|डॉट|டாட்|డాట్)\s+", ".", spoken)
    spoken = re.sub(r"\s*@\s*", "@", spoken)
    return address in (m.group(0).casefold() for m in EMAIL.finditer(spoken))


DIGITS = {
    word: str(value) for language in (
        "zero one two three four five six seven eight nine",
        "शून्य एक दो तीन चार पाँच छह सात आठ नौ",
        "பூஜ்ஜியம் ஒன்று இரண்டு மூன்று நான்கு ஐந்து ஆறு ஏழு எட்டு ஒன்பது",
        "సున్నా ఒకటి రెండు మూడు నాలుగు ఐదు ఆరు ఏడు ఎనిమిది తొమ్మిది",
        "ಸೊನ್ನೆ ಒಂದು ಎರಡು ಮೂರು ನಾಲ್ಕು ಐದು ಆರು ಏಳು ಎಂಟು ಒಂಬತ್ತು",
    ) for value, word in enumerate(language.split())
}
DIGITS.update({"oh": "0", "पांच": "5", "छः": "6", "छह": "6", "पूज्य": "0"})


def spoken_code(text: str) -> tuple[str, str]:
    """Extract and mask the code only while the caller is answering a code challenge."""
    normalized = unicodedata.normalize("NFKC", text)
    tokens = list(re.finditer(r"[^\s,.:;!?–—-]+", normalized))
    digits = ""
    start = end = 0
    for token in tokens:
        word = token[0].casefold()
        piece = "".join(str(unicodedata.decimal(ch)) for ch in word) if word.isdecimal() else DIGITS.get(word, "")
        if not piece:
            if len(digits) == 6:
                break
            digits = ""
            continue
        if not digits:
            start = token.start()
        end = token.end()
        digits += piece
    if len(digits) == 6:
        return digits, normalized[:start] + "[private digits]" + normalized[end:]
    return "", text


def field_in_speech(value: str, turns: str) -> bool:
    def fold(text: str) -> str:
        normalized = unicodedata.normalize("NFKC", text).casefold()
        return " ".join("".join(c if c.isalnum() or unicodedata.category(c).startswith("M") else " "
                                for c in normalized).split())
    clean = fold(value)
    return bool(clean and (" " + clean + " ") in (" " + fold(turns) + " "))


def clean_text(value: str, size: int) -> str:
    if len(value) > size or any(ord(c) < 32 for c in value):
        raise DeskError("Invalid contact details.", 422)
    return " ".join(value.split())


def delivery_fields(name: str, address: str, city: str, state: str, postal: str) -> Doc:
    values: Doc = {}
    if name:
        values["name"] = clean_text(name, 100)
    supplied = {k: clean_text(v, n) for k, v, n in (
        ("line1", address, 150), ("city", city, 80), ("state", state, 80), ("pincode", postal, 16)) if v}
    if supplied:
        values["address"] = supplied
    return values


def required(profile: Doc) -> list[str]:
    address = profile.get("address") or {}
    return [k for k in ("name", "phone") if not profile.get(k)] + [
        external for internal, external in (("line1", "service_address"), ("city", "city"),
        ("state", "state"), ("pincode", "postal_code")) if not address.get(internal)
    ]


async def deliver_code(email: str, digits: str, identifier: str) -> None:
    from .phone_runtime import phone_http
    message = EmailMessage()
    message["From"] = mailbox(OPERATIONS_CC)
    message["To"] = mailbox(email)
    message["Message-ID"] = f"<phone-{identifier}@vylkor-desk>"
    message["Subject"] = "Your Vylkor Desk hotline verification code"
    message.set_content(f"Your Vylkor Desk hotline code is {digits}. It expires in ten minutes. "
                        "Enter it only in the Vylkor Desk call you requested.")
    await send_message(Gateway(phone_http()), message)


def update_guest(current: Doc, fields: Doc) -> None:
    if "name" in fields:
        current["name"] = fields["name"]
    if "address" in fields:
        current["address"] = {**current.get("address", {}), **fields["address"]}


async def bind(call: PhoneCall, profile: Doc, generation: str = "", portal_guest: str = "") -> Doc:
    def link(row: Doc) -> None:
        call.check_origin(row)
        allowed = {"", profile["uid"]}
        if portal_guest:
            prior = row.get("customerProfile") or {}
            if (prior.get("phoneOnly") and prior.get("uid") == portal_guest
                    and str(prior.get("email", "")).casefold() == str(profile.get("email", "")).casefold()
                    and canonical_phone(str(prior.get("phone", ""))) == call.ani
                    and not any(row.get(k) for k in ("actions", "escalation", "_specialistCase", "_visitOffer", "_scheduledCallback"))):
                allowed.add(portal_guest)
        if row.get("_phoneEnded") or row.get("customerUid") not in allowed:
            raise DeskError("Telephone account binding unavailable.", 409)
        if generation:
            challenge = row.get("_phoneContact", {})
            if (not challenge and row.get("customerUid") == profile["uid"]
                    and row.get("_phoneEmailProof", {}).get("nonce") == generation):
                return
            if not challenge.get("verified") or challenge.get("nonce") != generation:
                raise DeskError("The verification code has changed.", 409)
            row["_phoneEmailProof"] = {k: challenge[k] for k in ("expires", "nonce", "digest")}
        row.update(customerUid=profile["uid"], customerProfile=profile)
        row.pop("_phoneContact", None)
    state = await call.desk.store.update(call.sid, link)
    if state.get("escalation") or state.get("_specialistCase"):
        await call.desk.reconcile_phone_pairing(call.sid)
    result = await call.verified_profile_receipt(profile)
    if fields := required(profile):
        result["requiredForVisit"] = fields
    return result


def accepted_mail_code(call: PhoneCall, row: Doc, code: str) -> bool:
    proof = row.get("_phoneEmailProof", {})
    return bool(proof.get("expires", 0) > time.time() and hmac.compare_digest(
        str(proof.get("digest", "")), mac("phone-mail-code", "|".join([call.sid, str(proof.get("nonce", "")), code]))))


async def confirm_contact(call: PhoneCall, code: str) -> Doc:
    # A transaction compares against the current generation; delayed submissions cannot bind its successor.
    def consume(row: Doc) -> None:
        call.check_origin(row)
        check = row.get("_phoneContact", {})
        if row.get("_phoneEnded") or check.get("delivery") != "sent" or check.get("expires", 0) < time.time():
            return
        if check.get("attempts", 0) >= 5 or check.get("verified"):
            return
        check["attempts"] += 1
        digest = mac("phone-mail-code", "|".join([call.sid, check["nonce"], code]))
        check["verified"] = hmac.compare_digest(check["digest"], digest)
    row = await call.desk.store.update(call.sid, consume)
    check = row.get("_phoneContact", {})
    if not check and row.get("customerUid") and accepted_mail_code(call, row, code):
        return await call.verified_profile_receipt(row["customerProfile"])
    if not check.get("verified") or not hmac.compare_digest(str(check.get("digest", "")),
            mac("phone-mail-code", "|".join([call.sid, str(check.get("nonce", "")), code]))):
        return {"verified": False, "status": "code_not_accepted"}
    profile = check["profile"]
    if not profile.get("phoneOnly"):
        # A registered user may have changed their contact while the code was in flight.
        from .customer_auth import read
        latest = await read(call.desk.store, "users", profile["uid"])
        if (str(latest.get("email", "")).casefold() != profile["email"].casefold()
            or canonical_phone(str(latest.get("phone", ""))) != call.ani):
            return {"verified": False, "status": "contact_changed"}
        profile = {**latest, "phone": call.ani}
    else:
        def merge(existing: Doc) -> None:
            if existing and (not existing.get("phoneOnly") or existing.get("email") != profile["email"]
                             or existing.get("phone") != profile["phone"]):
                raise DeskError("Contact identity changed.", 409)
            existing.update({k: profile[k] for k in ("uid", "email", "phone", "phoneOnly")}, updatedAt=now())
            existing.setdefault("name", "")
            update_guest(existing, profile)
        profile = await call.desk.store.resource("users", profile["uid"], merge)
    return await bind(call, profile, str(check["nonce"]))


async def verify_contact(call: PhoneCall, *, email: str = "", name: str = "", service_address: str = "",
                         city: str = "", state: str = "", postal_code: str = "", callback_phone: str = "",
                         verification_code: str = "") -> Doc:
    from .phone import find_profile
    row = await call.start()
    recorded = [r for r in row.get("transcript", []) if r.get("speaker") == "caller"]
    if not call.turn or not recorded or recorded[-1]["id"] != "cx-" + call.turn:
        return {"verified": False, "status": "caller_turn_required"}
    current = str(recorded[-1]["text"])
    if verification_code and (not row.get("customerUid") or row.get("customerProfile", {}).get("phoneOnly")):
        if not re.fullmatch(r"[0-9]{6}", verification_code):
            return {"verified": False, "status": "code_not_accepted"}
        return await call.lookup(verification_code)

    fields = delivery_fields(name, service_address, city, state, postal_code)
    recent = " ".join(str(r["text"]) for r in recorded[-12:])
    for label, value in ((k, v) for k, v in (("name", name), ("service_address", service_address),
                            ("city", city), ("state", state), ("postal_code", postal_code)) if v):
        # Six-digit Indian postal codes are redacted from ordinary transcripts. Their
        # keyed proof is scoped to this session and cannot reveal the original digits.
        if label == "postal_code" and mac("phone-postal", call.sid + "|" + value) in row.get("_phonePostalProof", []):
            continue
        if not field_in_speech(value, recent):
            return {"verified": bool(row.get("customerUid")), "status": "repeat_contact_field", "field": label}
    if row.get("customerUid"):
        profile = row["customerProfile"]
        if fields and profile.get("phoneOnly"):
            def edit(existing: Doc) -> None:
                if not existing.get("phoneOnly") or existing.get("uid") != row["customerUid"]:
                    raise DeskError("Contact update unavailable.", 409)
                update_guest(existing, fields)
                existing["updatedAt"] = now()
            profile = await call.desk.store.resource("users", row["customerUid"], edit)
            return await bind(call, profile)
        return {**await call.verified_profile_receipt(profile), "requiredForVisit": required(profile)}

    email = email.strip().casefold()
    mentioned = bool(email and email_mentioned(email, " ".join(str(r["text"]) for r in recorded[-6:])))
    if email and (len(email) > 254 or not EMAIL.fullmatch(email) or not mentioned):
        return {"verified": False, "status": "ask_caller_email"}
    registered = await find_profile(call.desk.store, call.ani, email)
    if registered and (email or CODE_REQUEST.search(current)):
        profile = {**registered, "phone": call.ani}
    elif email and mentioned:
        phone = call.ani or canonical_phone(callback_phone)
        if not phone:
            return {"verified": False, "status": "ask_callback_number"}
        if not call.ani and phone.lstrip("+")[-10:] not in re.sub(r"[^0-9]", "", " ".join(str(r["text"]) for r in recorded[-6:])):
            return {"verified": False, "status": "ask_callback_number"}
        uid = "phone.guest." + mac("phone-guest", email + "|" + phone)
        profile = {"uid": uid, "email": email, "phone": phone, "phoneOnly": True, **fields}
    else:
        return {"verified": False, "status": "ask_send_code" if registered else "ask_caller_email"}

    dest = str(profile["email"]).casefold()
    nonce = secrets.token_hex(12)
    code = f"{secrets.randbelow(1_000_000):06d}"
    def reserve(session: Doc) -> None:
        call.check_origin(session)
        pending = session.get("_phoneContact", {})
        if session.get("_phoneEnded") or session.get("customerUid"):
            raise DeskError("Telephone account binding unavailable.", 409)
        if pending.get("expires", 0) > time.time():
            return
        session["_phoneContact"] = {"nonce": nonce, "digest": mac("phone-mail-code", "|".join([call.sid, nonce, code])),
            "expires": int(time.time()) + TTL, "attempts": 0, "delivery": "pending", "profile": profile}
    session = await call.desk.store.update(call.sid, reserve)
    pending = session["_phoneContact"]
    if pending["nonce"] != nonce:
        if pending["profile"]["email"].casefold() != dest:
            return {"verified": False, "status": "challenge_in_progress"}
        return {"verified": False, "status": "enter_code" if pending["delivery"] == "sent" else pending["delivery"]}

    def rate(row: Doc) -> None:
        recent = [stamp for stamp in row.get("requests", []) if stamp > time.time() - 3600]
        if len(recent) >= 3:
            raise DeskError("Verification email limit reached.", 429)
        row["requests"] = [*recent, int(time.time())]
    outcome = "delivery_unconfirmed"
    try:
        await call.desk.store.resource("vylkor_phone_codes", "mail-rate-" + mac("mail-rate", dest), rate)
        await deliver_code(dest, code, nonce)
        outcome = "sent"
    except DeskError:
        outcome = "try_later"
    except Exception:
        # Retain the lease after uncertain provider acceptance; retries never generate a second code.
        pass
    def finish(session: Doc) -> None:
        entry = session.get("_phoneContact", {})
        if entry.get("nonce") == nonce:
            entry["delivery"] = outcome
    await call.desk.store.update(call.sid, finish)
    return {"verified": False, "status": "enter_code" if outcome == "sent" else outcome}
