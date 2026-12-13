"""Customer-owned callback appointments, Calendar invites and Cloud Tasks delivery."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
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
from .operations import active_priority_followup
from .storage import Doc, Store, callback_journal, now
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
            result = await api.workspace("POST", base, body=body, params={"sendUpdates":"none"})
        except ProviderHTTPError as exc:
            if exc.status_code != 409:
                raise
            result = {}
        if not result.get("htmlLink") or not result.get("start"):
            result = await api.workspace("GET", url)
        when = result.get("start", {}).get("dateTime", "")
        if (result.get("id") != event_id or result.get("status") == "cancelled"
                or result.get("extendedProperties", {}).get("private", {}).get("vylkorCallback") != row["id"]
                or parse_slot(when, False) != start or not result.get("htmlLink")
                or row["email"].casefold() not in {str(a.get("email", "")).casefold() for a in result.get("attendees", [])}):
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
    slot = datetime.now(UTC) + timedelta(seconds=30) if confirmation else parse_slot(row["slot"], False)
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
    invite = calendar_file(row["id"], slot, slot + timedelta(minutes=15), "Vylkor Desk callback",
                           field_mail.portal(), link[1], sequence=2 * (row["generation"] - 1) + int(ready))
    return await field_mail.send(row["email"], subject, generation_id(row) + ("-ready" if ready else "-scheduled"),
                                 (f"Hello {row['customerName']}, your callback is ringing in your portal. Use the join link below." if ready else
                                  f"Hello {row['customerName']}, your callback is scheduled. We will ring your portal and email a join link at the scheduled time."), fields, [link, *field_mail.portal_links()],
                                 ics=invite, primary=link)


def confirmation_state(row: Doc) -> Doc:
    sent = row.get("_effects", {}).get(f"confirmation-{row['generation']}", {}).get("state") == "done"
    return {**public(row), "emailSent":sent, "emailStatus":"accepted" if sent else "pending"}


async def provision_named(store: Store, row: Doc, *, confirm_now: bool = False) -> Doc:
    """These three provider writes have deterministic IDs, so they can overlap and safely replay."""
    i, gen = row["id"], row["generation"]
    journal = row.get("_effects", {})
    def done(name: str) -> bool:
        return bool(journal.get(name, {}).get("state") == "done")
    operations = {}
    if not done(f"calendar-{gen}"):
        operations[f"calendar-{gen}"] = calendar(row)
    if not done(f"task-{gen}"):
        operations[f"task-{gen}"] = enqueue(row)
    if not done(f"mail-task-{gen}"):
        operations[f"mail-task-{gen}"] = enqueue(row, confirmation=True)
    if not operations and (gen == 1 or done(f"cancel-{gen-1}")) and (not confirm_now or done(f"confirmation-{gen}")):
        return confirmation_state(row)
    outcomes = await asyncio.gather(*operations.values(), return_exceptions=True)
    receipts = {name:receipt for name,receipt in zip(operations, outcomes, strict=True) if isinstance(receipt, dict)}
    if gen > 1 and not done(f"cancel-{gen-1}") and (done(f"calendar-{gen}") or f"calendar-{gen}" in receipts):
        try:
            receipts[f"cancel-{gen-1}"] = await calendar({**row, "generation":gen-1}, True)
        except Exception as exc:
            outcomes.append(exc)
    def commit(current: Doc) -> None:
        if current.get("generation") != gen:
            raise HTTPException(409, "A newer callback replaced this time.")
        effects = current.setdefault("_effects", {})
        for name,receipt in receipts.items():
            if effects.get(name, {}).get("state") != "done":
                effects[name] = {"state":"done", "receipt":receipt, "updatedAt":now()}
        if cal := effects.get(f"calendar-{gen}", {}).get("receipt"):
            current["calendarUrl"] = cal["calendarUrl"]
    if any(isinstance(result, BaseException) for result in outcomes):
        await store.resource(CALLBACKS, i, commit)
        raise HTTPException(503, "Callback saved. A provider receipt is still pending.")
    if not confirm_now:
        return confirmation_state(await store.resource(CALLBACKS, i, commit))

    # Journal the verified provider results and claim the Gmail send in one transaction.
    acknowledgement = await deliver_notice(store, row, ready=False, before_mail=commit)
    if acknowledgement["status"] != "accepted":
        raise HTTPException(409, "A newer appointment replaced this confirmation.")
    calendar_url = receipts.get(f"calendar-{gen}", {}).get("calendarUrl") or row["calendarUrl"]
    return {**public(row), "calendarUrl":calendar_url, "emailSent":True, "emailStatus":"accepted"}


async def ready_for_delivery(store: Store, row: Doc) -> Doc:
    if not row.get("_namedProvision"):
        return row
    gen = row["generation"]
    required = [f"calendar-{gen}", f"task-{gen}", f"mail-task-{gen}"]
    if gen > 1:
        required.append(f"cancel-{gen-1}")
    def ready(current: Doc) -> bool:
        return all(current.get("_effects", {}).get(key, {}).get("state") == "done" for key in required)
    if ready(row):
        return row
    # A very fast Cloud Task can arrive during the originating request’s Calendar readback.
    if datetime.now(UTC) - datetime.fromisoformat(row["updatedAt"]) < timedelta(seconds=12):
        await asyncio.sleep(2)
        row = await doc_read(store, CALLBACKS, row["id"])
        if row.get("generation") != gen or ready(row):
            return row
        raise HTTPException(503, "The matching booking is still being verified.")
    await provision_named(store, row)
    return await doc_read(store, CALLBACKS, row["id"])


class SupersededNotice(Exception):
    """The scheduled time or ring status changed before the email was claimed."""


async def deliver_notice(store: Store, row: Doc, *, ready: bool,
                         before_mail: Callable[[Doc], None] | None = None) -> Doc:
    generation = row["generation"]
    def current(doc: Doc) -> None:
        if doc.get("generation") != generation or (ready and doc.get("status") != "ringing"):
            raise SupersededNotice
        if before_mail:
            before_mail(doc)
    name = ("ready-" if ready else "confirmation-") + str(generation)
    try:
        await effect(store, CALLBACKS, row["id"], name, lambda: notify(row, ready), before_claim=current)
    except SupersededNotice:
        return {"status":"superseded"}
    return {"status":"accepted"}


async def confirm_email(store: Store, callback_id: str, generation: int) -> Doc:
    row = await doc_read(store, CALLBACKS, callback_id)
    if row.get("generation") != generation:
        return {"status":"superseded"}
    row = await ready_for_delivery(store, row)
    if row.get("generation") != generation:
        return {"status":"superseded"}
    if not row.get("calendarUrl"):
        raise HTTPException(503, "The matching Calendar appointment is not ready.")
    return await deliver_notice(store, row, ready=False)


async def provision(store: Store, row: Doc, *, defer_notice: bool = False) -> Doc:
    if os.getenv("VYLKOR_FCR_TASK_QUEUE"):
        return await provision_named(store, row, confirm_now=not defer_notice)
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
    await confirm_email(store, i, gen)
    return confirmation_state(await doc_read(store, CALLBACKS, i))



async def schedule(store: Store, uid: str, body: Appointment, *, defer_notice: bool = False,
                   _profile: Doc | None = None) -> Doc:
    profile = _profile if _profile is not None else await doc_read(store, "users", uid)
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
                   phone=profile["phone"], generation=1, status="scheduled", createdAt=now(), updatedAt=now(), _request=inputs,
                   _namedProvision=bool(os.getenv("VYLKOR_FCR_TASK_QUEUE")))
    with callback_journal():
        return await provision(store, await store.resource(CALLBACKS, i, reserve), defer_notice=defer_notice)


class AppointmentNotProvisioned(HTTPException):
    """A known voice request can resume its original provider journal before moving it."""


async def reschedule(store: Store, uid: str, i: str, slot: str, *, defer_notice: bool = False) -> Doc:
    when = parse_slot(slot).isoformat()
    def move(row: Doc) -> None:
        if not row:
            raise AppointmentNotProvisioned(404, "Callback unavailable.")
        authorized(row, uid)
        if row["status"] not in {"scheduled", "ringing"}:
            raise HTTPException(409, "This callback has already been answered.")
        if row["slot"] == when:
            return
        old = row["generation"]
        effects = row.get("_effects", {})
        # A queued old notice can be superseded. A Gmail call already holding the claim must finish.
        if any(effects.get(f"{kind}-{old}", {}).get("state") == "sending" for kind in ("confirmation", "ready")):
            raise HTTPException(409, "The previous email is currently being sent. Retry the time change after its receipt.")
        required = [f"confirmation-{old}"]
        if row.get("_namedProvision") or f"mail-task-{old}" in effects:
            required = [f"calendar-{old}", f"task-{old}", f"mail-task-{old}"]
            if old > 1:
                required.append(f"cancel-{old-1}")
        if any(effects.get(key, {}).get("state") != "done" for key in required):
            raise AppointmentNotProvisioned(409, "The previous appointment is still being confirmed.")
        row.update(generation=row["generation"] + 1, status="scheduled", slot=when, updatedAt=now(),
                   _namedProvision=bool(os.getenv("VYLKOR_FCR_TASK_QUEUE")))
        for key in ("calendarUrl","sessionId","answerChannel"):
            row.pop(key,None)
    with callback_journal():
        return await provision(store, await store.resource(CALLBACKS, i, move), defer_notice=defer_notice)


async def ring(store: Store, i: str, generation: int | None) -> Doc:
    manual = generation is None
    original = await doc_read(store, CALLBACKS, i)
    if original and (generation is None or original.get("generation") == generation):
        await ready_for_delivery(store, original)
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
        await deliver_notice(store, row, ready=True)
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


async def execute_voice_callback(desk: Desk, sid: str, args: Doc, caller_text: str,
                                 turn_id: str, language: str, *, recorded: Doc | None = None) -> Doc:
    """Authorize from the recorded customer turn and replay the same provider journal on retry."""
    from .call_outcomes import verified_profile
    from .text_intent import NO_ACTION, appliance_in, callback_requested, confirmed, requested_callback_slot

    # Both voice adapters already persist this transcript. The transaction below checks it again.
    session = recorded if recorded is not None and recorded.get("id") == sid else await desk.store.get(sid)
    def authorized_call(record: Doc) -> bool:
        return verified_profile(record) and (record["status"] in {"ready", "active"} or active_priority_followup(record))
    if not authorized_call(session):
        raise HTTPException(403, "A verified active customer call is required.")
    turns = [r for r in session.get("transcript", []) if r.get("speaker") == "caller"]
    if not turns or turns[-1]["id"] != turn_id or turns[-1]["text"].strip() != caller_text.strip():
        raise HTTPException(409, "Record the current customer request before scheduling.")
    current = turns[-1]
    anchor = datetime.fromisoformat(current["time"]).astimezone(IST)
    clock = requested_callback_slot(caller_text, anchor)
    stated_clock = clock is not None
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
    selected = clock.astimezone(IST).replace(microsecond=0)
    if session.get("sourceChannel") == "google-cx":
        # A spoken clock is presented at minute precision. Keep a very near relative
        # request in its intended minute when rounding would already be too late.
        minute = selected.replace(second=0)
        if minute > anchor + timedelta(seconds=5):
            selected = minute
    slot = selected.isoformat()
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
        most_recent = next((r for r in reversed(row.get("transcript", [])) if r.get("speaker") == "caller"), None)
        if (not most_recent or most_recent["id"] != turn_id or most_recent["text"].strip() != caller_text.strip()
                or row.get("customerUid") != session["customerUid"] or not authorized_call(row)):
            raise HTTPException(409, "The authorized customer turn changed.")
        prior = row.get("_voiceCallback") or {}
        if prior.get("turn") == turn_id:
            return
        if prior and not separate:
            same_request = (affirmative and not stated_clock) or (relative_seconds is not None and prior.get("relativeSeconds") == relative_seconds)
            prior.update(turn=turn_id, source=latest_request["id"])
            if row.get("sourceChannel") == "google-cx" and prior.get("slot"):
                # Older phone journals and very short relative requests can include seconds.
                same_request |= parse_slot(prior["slot"], False).replace(second=0, microsecond=0) == selected.replace(second=0)
            if not same_request:
                prior.update(slot=slot, relativeSeconds=relative_seconds)
            return
        row["_voiceCallback"] = {**inputs, "initial":inputs, "turn":turn_id, "source":latest_request["id"],
                                 "relativeSeconds":relative_seconds, "key":fingerprint(sid + "/" + turn_id)}
    state, profile = await asyncio.gather(desk.store.update(sid, claim), doc_read(desk.store, "users", session["customerUid"]))
    bound = state["_voiceCallback"]
    initial = bound.get("initial") or bound
    request_key = fingerprint(sid + "/" + bound["key"])
    customer = session["customerUid"]
    if profile.get("uid") != customer or not profile.get("email") or not profile.get("phone"):
        raise HTTPException(422, "Complete the signed-in service profile before scheduling.")
    body = Appointment(slot=initial["slot"], appliance=initial["appliance"], issue=initial["issue"],
                       language=initial["language"], requestId=request_key)
    if bound["slot"] != initial["slot"]:
        appointment_id = fingerprint(customer + "/" + request_key)[:32]
        try:
            result = await reschedule(desk.store, customer, appointment_id, bound["slot"])
        except AppointmentNotProvisioned:
            await schedule(desk.store, customer, body, _profile=profile)
            result = await reschedule(desk.store, customer, appointment_id, bound["slot"])
    else:
        result = await schedule(desk.store, customer, body, _profile=profile)
        # A customer can move a revised appointment back to the original time.
        if result["slot"] != bound["slot"]:
            result = await reschedule(desk.store, customer, result["id"], bound["slot"])
    chosen = parse_slot(result["slot"], False)
    days = (chosen.date() - datetime.now(IST).date()).days
    return {**result, "success":True, "status":"scheduled", "externalId":result["id"],
            "localDate":chosen.strftime("%d %B %Y"), "localTime":chosen.strftime("%I:%M %p IST"),
            "localDay":{0:"today", 1:"tomorrow"}.get(days, chosen.strftime("%A")),
            "proofUrl":result["calendarUrl"], "delivery":"in-app ring and email",
            "deliveryDetails":"The portal rings at the scheduled time. The ready email includes a one-tap join link and Calendar invite."}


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
