"""Customer-owned callback appointments, Calendar invites and Cloud Tasks delivery."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import os
import re
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
import httpx

from vylkor_mcp.http import Gateway, ProviderHTTPError
from vylkor_mcp.mail import calendar_file
from . import field_mail
from .cloud_auth import adc_token
from .customer_auth import Input, mac, opened, signed
from .field_data import CALLBACKS, doc_read, effect, rows, settings
from .storage import Doc, Store, now
from pydantic import Field

if TYPE_CHECKING:
    from .service import Desk

IST = ZoneInfo("Asia/Kolkata")
PURPOSE = "scheduled-callback-ring"
LANGUAGES = {"ENGLISH", "HINDI", "TAMIL", "TELUGU", "KANNADA", "MALAYALAM", "MARATHI", "BENGALI",
             "GUJARATI", "PUNJABI", "HINGLISH", "TANGLISH", "AUTO"}
VISIBLE = ("id", "slot", "appliance", "issue", "language", "status", "calendarUrl", "createdAt", "updatedAt", "answerChannel")


class Slot(Input):
    slot: str = Field(min_length=10, max_length=64)


class Appointment(Slot):
    appliance: str = Field(min_length=1, max_length=90)
    issue: str = Field(min_length=2, max_length=600)
    language: str = Field(min_length=2, max_length=24)
    requestId: str = Field(min_length=1, max_length=180)


def parse_slot(value: str, future: bool = True) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, "Choose an ISO date and time in India Standard Time.") from None
    dt = (dt.replace(tzinfo=IST) if dt.tzinfo is None else dt).astimezone(IST)
    if future and not datetime.now(UTC) + timedelta(seconds=5) < dt <= datetime.now(UTC) + timedelta(days=29):
        raise HTTPException(422, "Choose a future callback within 29 days.")
    return dt


def public(row: Doc) -> Doc:
    return {k: row[k] for k in VISIBLE if k in row}


def authorized(row: Doc, uid: str) -> None:
    if not uid or row.get("customerUid") != uid:
        raise HTTPException(404, "Callback unavailable.")


def fingerprint(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def generation_id(row: Doc) -> str:
    return fingerprint(f"{row['id']}/{row['generation']}")


async def calendar(row: Doc, remove: bool = False) -> Doc:
    target = quote(os.environ["GOOGLE_CALENDAR_ID"], safe="")
    base = f"https://www.googleapis.com/calendar/v3/calendars/{target}/events"
    event_id = generation_id(row)
    url = base + "/" + event_id
    start = parse_slot(row["slot"], False)
    body = {"id": event_id, "summary": "Vylkor Desk scheduled callback", "visibility": "private",
            "transparency": "transparent", "description": "Join your scheduled Vylkor Desk call in the signed-in customer portal.",
            "attendees": [{"email": row["email"]}], "guestsCanInviteOthers": False, "guestsCanSeeOtherGuests": False,
            "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Kolkata"},
            "end": {"dateTime": (start + timedelta(minutes=15)).isoformat(), "timeZone": "Asia/Kolkata"},
            "extendedProperties": {"private": {"vylkorCallback": row["id"]}}}
    async with httpx.AsyncClient(timeout=12) as client:
        api = Gateway(client)
        if remove:
            # Calendar PATCH gives a verifiable JSON body, unlike DELETE's 204.
            try:
                receipt = await api.workspace("PATCH", url, body={"status": "cancelled"})
                if receipt.get("status") != "cancelled":
                    raise ValueError("Calendar cancellation is pending.")
            except ProviderHTTPError as exc:
                if exc.status_code not in {404,410}:
                    raise
            return {"cancelled": True}
        try:
            await api.workspace("POST", base, body=body, params={"sendUpdates":"none"})
        except ProviderHTTPError as exc:
            if exc.status_code != 409:
                raise
        result = await api.workspace("GET", url)
        when = result.get("start", {}).get("dateTime", "")
        if (result.get("id") != event_id or result.get("status") == "cancelled"
                or result.get("extendedProperties", {}).get("private", {}).get("vylkorCallback") != row["id"]
                or parse_slot(when, False) != start or not result.get("htmlLink")):
            raise ValueError("Calendar could not confirm the appointment.")
        return {"calendarUrl": result["htmlLink"], "eventId": event_id}


async def enqueue(row: Doc, *, confirmation: bool = False) -> Doc:
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    location = os.environ.get("VYLKOR_CALLBACK_TASK_LOCATION") or os.environ["GOOGLE_CLOUD_LOCATION"]
    queue = os.getenv("VYLKOR_CALLBACK_TASK_QUEUE") or os.environ["VYLKOR_FCR_TASK_QUEUE"]
    origin = urlsplit(field_mail.portal())
    if (origin.scheme != "https" or not origin.hostname or origin.path or origin.query or origin.fragment
            or origin.username or origin.password or not all(re.fullmatch(r"[a-zA-Z0-9_-]+", v) for v in (project, location, queue))):
        raise ValueError("Invalid callback queue configuration.")
    parent = f"projects/{project}/locations/{location}/queues/{queue}"
    unique = generation_id(row)
    tag = "callback-confirm" if confirmation else "callback"
    name = f"{parent}/tasks/{tag}-{unique}"
    target = f"{origin.geturl()}/internal/scheduled-callbacks/{row['id']}/{row['generation']}"
    if confirmation:
        target += "/confirmation"
    slot = datetime.now(UTC) if confirmation else parse_slot(row["slot"], False)
    ttl = max(3600, int((slot-datetime.now(UTC)).total_seconds()) + 7 * 86400)
    headers = {"X-Vylkor-Callback": signed(PURPOSE + ("-confirmation" if confirmation else ""), unique, ttl)}
    req: Doc = {"httpMethod": "POST", "url": target, "headers": headers}
    if identity := os.getenv("VYLKOR_CALLBACK_TASK_IDENTITY"):
        req["oidcToken"] = {"serviceAccountEmail": identity, "audience": origin.geturl()}
    task = {"name": name, "scheduleTime": slot.astimezone(UTC).isoformat(), "httpRequest": req}
    token = await asyncio.to_thread(adc_token)
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(f"https://cloudtasks.googleapis.com/v2/{parent}/tasks",
                                     headers={"Authorization": "Bearer " + token}, json={"task": task})
    if response.status_code == 409 and response.json().get("error", {}).get("status") == "ALREADY_EXISTS":
        return {"task": name}
    response.raise_for_status()
    if response.json().get("name") != name:
        raise ValueError("Cloud Tasks did not confirm the callback.")
    return {"task": name}


async def authorize_task(request: Request, callback_id: str, generation: int, *, confirmation: bool = False) -> None:
    expected = fingerprint(f"{callback_id}/{generation}")
    if opened(PURPOSE + ("-confirmation" if confirmation else ""), request.headers.get("X-Vylkor-Callback", "")) != expected:
        raise HTTPException(403, "Task identity required.")
    if identity := os.getenv("VYLKOR_CALLBACK_TASK_IDENTITY"):
        from google.oauth2.id_token import verify_oauth2_token
        from google.auth.transport.requests import Request as GoogleRequest
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        try:
            claims = await asyncio.to_thread(verify_oauth2_token, token, GoogleRequest(), field_mail.portal())
        except Exception:
            raise HTTPException(403, "Task identity unavailable.") from None
        if claims.get("email") != identity or claims.get("email_verified") is not True:
            raise HTTPException(403, "Callback task identity differs.")


async def notify(row: Doc, ready: bool) -> Doc:
    slot = parse_slot(row["slot"], False)
    view_url = field_mail.portal() + "/?callback=" + quote(row["id"], safe="")
    link = ("Answer Call Now", view_url + "&answer=1") if ready else ("View scheduled callback", view_url)
    subject = "Your Scheduled Vylkor Desk Call Is Ready Now" if ready else "Your Vylkor Desk callback is scheduled"
    fields = [("Appliance", row["appliance"]), ("Issue", row["issue"]), ("Preferred language", row["language"]),
              ("Callback time (IST)", slot.strftime("%d %b %Y, %I:%M %p")), ("Phone", row["phone"])]
    invite = None if ready else calendar_file(row["id"], slot, slot + timedelta(minutes=15), "Vylkor Desk callback",
                                               field_mail.portal(), link[1])
    return await field_mail.send(row["email"], subject, generation_id(row) + ("-ready" if ready else "-scheduled"),
                                 f"Hello {row['customerName']}, {subject.lower()}.", fields, [link, *field_mail.portal_links()],
                                 ics=invite, primary=link)


async def confirm_email(store: Store, callback_id: str, generation: int) -> Doc:
    row = await doc_read(store, CALLBACKS, callback_id)
    if row.get("generation") != generation:
        return {"status":"superseded"}
    if not row.get("calendarUrl"):
        raise HTTPException(503, "The matching Calendar appointment is not ready.")
    await effect(store, CALLBACKS, callback_id, f"confirmation-{generation}", lambda: notify(row, False))
    return {"status":"accepted"}


async def provision(store: Store, row: Doc, *, defer_notice: bool = False) -> Doc:
    i, gen = row["id"], row["generation"]
    async def ensure_current() -> None:
        if (await doc_read(store, CALLBACKS, i)).get("generation") != gen:
            raise HTTPException(409, "A newer appointment replaced this time.")
    await ensure_current()
    cal = await effect(store, CALLBACKS, i, f"calendar-{gen}", lambda: calendar(row), replayable=True)
    def link(data: Doc) -> None:
        if data["generation"] == gen:
            data["calendarUrl"] = cal["calendarUrl"]
    await store.resource(CALLBACKS, i, link)
    if gen > 1:
        await effect(store, CALLBACKS, i, f"cancel-{gen-1}",
                     lambda: calendar({**row, "generation": gen - 1}, True), replayable=True)
    await ensure_current()
    await effect(store, CALLBACKS, i, f"task-{gen}", lambda: enqueue(row), replayable=True)
    await ensure_current()
    if defer_notice and os.getenv("VYLKOR_FCR_TASK_QUEUE"):
        await effect(store, CALLBACKS, i, f"mail-task-{gen}", lambda: enqueue(row, confirmation=True), replayable=True)
    else:
        await confirm_email(store, i, gen)
    fresh = await doc_read(store, CALLBACKS, i)
    status = fresh.get("_effects", {}).get(f"confirmation-{gen}", {}).get("state", "queued")
    return {**public(fresh), "emailSent":status == "done", "emailStatus":"accepted" if status == "done" else "pending"}


async def schedule(store: Store, uid: str, body: Appointment, *, defer_notice: bool = False) -> Doc:
    profile = await doc_read(store, "users", uid)
    if not uid or profile.get("uid") != uid or not profile.get("phone") or not profile.get("email"):
        raise HTTPException(422, "Save your signed-in service profile before scheduling.")
    slot = parse_slot(body.slot, False).isoformat()
    language = body.language.upper()
    if language not in LANGUAGES:
        raise HTTPException(422, "Choose a supported callback language.")
    i = fingerprint(uid + "/" + body.requestId)[:32]
    inputs = {"slot": slot, "language": language, "issue": body.issue, "appliance": body.appliance}
    def reserve(row: Doc) -> None:
        if row:
            authorized(row, uid)
            if row.get("_request") != inputs:
                raise HTTPException(409, "This scheduling request was already used.")
            return
        parse_slot(slot)
        row.update(inputs, id=i, customerUid=uid, customerName=profile["name"], email=profile["email"],
                   phone=profile["phone"], generation=1, status="scheduled", createdAt=now(), updatedAt=now(), _request=inputs)
    return await provision(store, await store.resource(CALLBACKS, i, reserve), defer_notice=defer_notice)


async def reschedule(store: Store, uid: str, i: str, slot: str, *, defer_notice: bool = False) -> Doc:
    when = parse_slot(slot).isoformat()
    def move(row: Doc) -> None:
        authorized(row, uid)
        if row["status"] not in {"scheduled", "ringing"}:
            raise HTTPException(409, "This callback has already been answered.")
        if row["slot"] == when:
            return
        # Serialize completed provisioning before advancing generations.
        if not any(row.get("_effects", {}).get(f"{kind}-{row['generation']}", {}).get("state") == "done"
                   for kind in ("confirmation", "mail-task")):
            raise HTTPException(409, "The previous appointment is still being confirmed.")
        row.update(generation=row["generation"] + 1, status="scheduled", slot=when, updatedAt=now())
        for key in ("calendarUrl","sessionId","answerChannel"):
            row.pop(key,None)
    return await provision(store, await store.resource(CALLBACKS, i, move), defer_notice=defer_notice)


async def ring(store: Store, i: str, generation: int | None) -> Doc:
    manual = generation is None
    def mark(row: Doc) -> None:
        if not row:
            raise HTTPException(404, "Callback unavailable.")
        if generation is not None and generation != row["generation"]:
            return
        if row["status"] in {"answered","completed"}:
            if manual:
                raise HTTPException(409, "The callback has already been answered.")
            return
        if not manual and parse_slot(row["slot"], False) > datetime.now(UTC) + timedelta(seconds=2):
            raise HTTPException(503, "The callback time has not arrived.")
        if row["status"] == "scheduled":
            row.update(status="ringing", ringGeneration=row["generation"], updatedAt=now())
    row = await store.resource(CALLBACKS, i, mark)
    if (generation is None or row["generation"] == generation) and row.get("ringGeneration") == row["generation"]:
        await effect(store, CALLBACKS, i, f"ready-{row['generation']}", lambda: notify(row, True))
    return public(row)


async def answer(desk: Desk, uid: str, i: str) -> Doc:
    from .service import new_call_document
    def claim(row: Doc) -> None:
        authorized(row, uid)
        if row["status"] not in {"ringing","answered"} or row.get("answerChannel", "web") != "web":
            raise HTTPException(409, "This callback is not ringing in the portal.")
        sid = fingerprint("callback-session/" + generation_id(row))[:32]
        row.update(answerChannel="web", sessionId=sid, updatedAt=now())
    row = await desk.store.resource(CALLBACKS, i, claim)
    sid = row["sessionId"]
    token = mac("callback-session", i + "/" + uid + "/" + sid)
    try:
        doc = await desk.store.get(sid)
    except KeyError:
        profile = await doc_read(desk.store, "users", uid)
        if profile.get("uid") != uid:
            raise HTTPException(422,"Save your signed-in service profile before answering.")
        recent = await desk.store.read_customer_records(uid)
        doc = new_call_document(sid, row["language"], profile, recent, desk.store.name, token)
        doc["_scheduledCallback"] = {k: row[k] for k in ("id","issue","appliance","language","customerName")}
        doc["_refundThreshold"] = (await settings(desk.store))["refundThreshold"]
        from google.api_core.exceptions import AlreadyExists
        try:
            await desk.store.create(doc)
        except AlreadyExists:
            doc = await desk.store.get(sid)
    if doc["customerUid"] != uid or (doc.get("_scheduledCallback") or {}).get("id") != i:
        raise HTTPException(409, "The callback voice session could not be verified.")
    if doc.get("status") in {"completed","resolved"}:
        await complete_for_session(desk.store, doc)
        raise HTTPException(409, "This callback is complete.")
    return {**await desk.snapshot(doc), "accessToken": token}


async def create_for_voice(desk: Desk, session_id: str, slot: str, appliance: str, issue: str, language: str,
                           request_id: str) -> Doc:
    from .call_outcomes import verified_profile
    doc = await desk.store.get(session_id)
    if not verified_profile(doc) or doc["status"] in {"supervisor","escalated","completed","resolved"}:
        raise HTTPException(403, "A verified active customer call is required.")
    return await schedule(desk.store, doc["customerUid"], Appointment(slot=slot, appliance=appliance, issue=issue,
                          language=language, requestId=fingerprint(session_id + "/" + request_id)), defer_notice=True)


async def execute_voice_callback(desk: Desk, sid: str, args: Doc, caller_text: str,
                                 turn_id: str, language: str) -> Doc:
    """Authorize from the recorded customer turn and replay the same provider journal on retry."""
    from .call_outcomes import verified_profile
    from .text_intent import NO_ACTION, appliance_in, callback_requested, confirmed, requested_callback_slot

    session = await desk.store.get(sid)
    if not verified_profile(session) or session["status"] in {"completed", "resolved", "supervisor", "escalated"}:
        raise HTTPException(403, "A verified active customer call is required.")
    turns = [r for r in session.get("transcript", []) if r.get("speaker") == "caller"]
    if not turns or turns[-1]["id"] != turn_id or turns[-1]["text"].strip() != caller_text.strip():
        raise HTTPException(409, "Record the current customer request before scheduling.")
    current = turns[-1]
    anchor = datetime.fromisoformat(current["time"]).astimezone(IST)
    clock = requested_callback_slot(caller_text, anchor)
    latest_request = next((r for r in reversed(turns[-8:]) if callback_requested(r["text"])), None)
    affirmative = confirmed(caller_text) or caller_text.strip(" .!?।").casefold() in {"అవును", "ஆம்", "ಹೌದು", "അതെ"}
    if (not latest_request or NO_ACTION.search(caller_text) or
            (latest_request["id"] != turn_id and not (clock or affirmative))):
        raise HTTPException(422, "A callback needs a request from the customer.")
    if clock is None:
        clock = requested_callback_slot(latest_request["text"], datetime.fromisoformat(latest_request["time"]))
    if clock is None:
        # Beyond the local clock grammar, require actual time wording before accepting a model translation.
        original_timing = caller_text + " " + latest_request["text"]
        if not re.search(r"\d|minutes?|weeks?|hours?|tomorrow|morning|afternoon|evening|मिनट|घंट|बजे|மணி|நிமிட|గంట|నిమిష|ನಿಮಿಷ|മിനിറ്റ്", original_timing, re.I):
            raise HTTPException(422, "Ask for the requested callback time.")
        clock = parse_slot(str(args.get("slot") or ""), False)
    slot = clock.astimezone(IST).replace(microsecond=0).isoformat()
    history = [r["text"] for r in turns[-16:]]
    appliance = str(appliance_in(" ".join(history)) or args.get("appliance") or "Appliance service")[:90]
    subject = next((t for t in history if appliance_in(t) and len(t.split()) > 4 and not callback_requested(t)), "")
    issue = str(args.get("issue") or subject or (appliance + " follow-up"))[:600]
    if not issue.strip():
        issue = appliance + " follow-up"
    names = {"en":"ENGLISH","hi":"HINDI","ta":"TAMIL","te":"TELUGU","kn":"KANNADA","ml":"MALAYALAM"}
    lang = names.get(language.lower(), language.upper())
    if lang not in LANGUAGES or lang == "AUTO":
        lang = str(args.get("language") or session.get("dialect") or "ENGLISH").upper()
    if lang not in LANGUAGES or lang == "AUTO":
        lang = "ENGLISH"

    inputs = {"slot":slot, "appliance":appliance, "issue":issue, "language":lang}
    relative_seconds = int((clock - anchor.replace(microsecond=0)).total_seconds()) if re.search(
        r"\b(?:in|after)\s+\w+\s+(?:min|hour|hr)", caller_text, re.I) else None
    separate = bool(re.search(r"\b(?:another|second|separate|additional)\s+callback\b", caller_text, re.I))
    def claim(row: Doc) -> None:
        prior = row.get("_voiceCallback") or {}
        if prior.get("turn") == turn_id:
            return
        if prior and not separate:
            same_request = affirmative or (relative_seconds is not None and prior.get("relativeSeconds") == relative_seconds)
            prior.update(turn=turn_id, source=latest_request["id"])
            if not same_request:
                prior.update(slot=slot, relativeSeconds=relative_seconds)
            return
        row["_voiceCallback"] = {**inputs, "initial":inputs, "turn":turn_id, "source":latest_request["id"],
                                 "relativeSeconds":relative_seconds, "key":fingerprint(sid + "/" + turn_id)}
    bound = (await desk.store.update(sid, claim))["_voiceCallback"]
    initial = bound.get("initial") or bound
    result = await create_for_voice(desk, sid, initial["slot"], initial["appliance"], initial["issue"], initial["language"], bound["key"])
    if result["slot"] != bound["slot"]:
        result = await reschedule(desk.store, session["customerUid"], result["id"], bound["slot"], defer_notice=True)
    # Gmail acceptance is independently journaled by the signed confirmation task.
    return {**result, "success": True, "status": "scheduled", "externalId": result["id"],
            "proofUrl":result["calendarUrl"], "delivery":"in-app ring and email"}


async def due_for_phone(desk: Desk, verified_customer_uid: str, phone_session_id: str) -> Doc:
    if not verified_customer_uid:
        return {}
    doc = await desk.store.get(phone_session_id)
    if doc.get("customerUid") != verified_customer_uid or doc.get("sourceChannel") != "google-cx":
        return {}
    candidates = await rows(desk.store, CALLBACKS, "customerUid", verified_customer_uid)
    for item in sorted(candidates, key=lambda r: r["slot"]):
        if item.get("answerChannel") == "web" or not (item["status"] == "ringing" or item.get("sessionId") == phone_session_id):
            continue
        def claim(row: Doc) -> None:
            authorized(row, verified_customer_uid)
            if row["status"] == "ringing" and row.get("answerChannel") != "web":
                row.update(status="answered", answerChannel="phone", sessionId=phone_session_id, updatedAt=now())
        claimed = await desk.store.resource(CALLBACKS, item["id"], claim)
        if claimed.get("sessionId") == phone_session_id and claimed["status"] == "answered":
            info = {k: claimed[k] for k in ("id","slot","issue","appliance","language","customerName","status")}
            await desk.store.update(phone_session_id, lambda d: d.update(_scheduledCallback=info))
            return info
    return {}


def mark_web_connected(row: Doc, doc: Doc) -> None:
    if (row.get("sessionId") != doc["id"] or row.get("customerUid") != doc.get("customerUid")
            or row.get("answerChannel") != "web" or row.get("status") not in {"answered", "ringing"}):
        raise HTTPException(409, "This appointment was rescheduled or answered on another channel.")
    if row["status"] == "ringing":
        row.update(status="answered", updatedAt=now())


async def connected_for_session(store: Store, doc: Doc) -> None:
    if i := (doc.get("_scheduledCallback") or {}).get("id"):
        await store.resource(CALLBACKS, i, lambda row: mark_web_connected(row, doc))


async def complete_for_session(store: Store, doc: Doc) -> None:
    callback = doc.get("_scheduledCallback") or {}
    if i := callback.get("id"):
        def complete(row: Doc) -> None:
            if row.get("sessionId") == doc["id"] and row.get("customerUid") == doc.get("customerUid") and row.get("status") == "answered":
                row.update(status="completed", updatedAt=now())
        await store.resource(CALLBACKS, i, complete)
