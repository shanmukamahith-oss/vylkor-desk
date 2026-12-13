from collections import Counter
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend import phone_runtime, service
from backend.phone import PhoneCall
from backend.phone_runtime import PhoneDesk
from backend.service import Desk
from backend.storage import MemoryStore
from vylkor_mcp import ToolHub
from vylkor_mcp.live import LiveTools
from vylkor_mcp import mail


@pytest.mark.parametrize("first_enqueue_fails", [False, True])
async def test_core_phone_booking_sends_once_and_web_worker_recovers_optional_exports(monkeypatch, first_enqueue_fails):
    from backend.tests.test_customer_operations import PROFILE, SLOT, Records
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "dispatch")
    monkeypatch.setenv("GOOGLE_SLIDES_ID", "week")
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "receipt-queue")
    monkeypatch.setattr(phone_runtime, "zendesk_enabled", lambda:False)
    monkeypatch.setattr(service, "zendesk_enabled", lambda:False)
    enqueued = AsyncMock(side_effect=[OSError("queue disconnected"), None] if first_enqueue_fails else [None])
    monkeypatch.setattr(service, "enqueue_receipt", enqueued)
    counts = Counter()
    def provider(name, args):
        counts[name] += 1
        return {"book_dispatch": {"eventId":"event", "slot":args.get("slot"), "ticketId":args.get("ticketId")},
                "send_receipt":{"messageId":"customer-message"}, "send_dispatch":{"messageId":"staff-message"},
                "publish_visit_reference":{"eventId":"public-event"}, "append_ledger":{"updatedRange":"Ledger!A1:D1"},
                "generate_slides":{"presentationId":"weekly"}, "create_service_document":{"documentId":"summary"}}[name]
    async def pooled(self, name, args):
        return provider(name, args)
    async def original(self, name, args, sid):
        return provider(name, args)
    monkeypatch.setattr(LiveTools, "execute", pooled)
    monkeypatch.setattr(ToolHub, "execute", original)
    guest = deepcopy(PROFILE)
    store = Records()
    store.resources["users", guest["uid"]] = guest
    desk = PhoneDesk(store)
    async with phone_runtime.phone_lifespan(None):
        sid = (await desk.create(customer_profile=guest))["id"]
        await store.update(sid, lambda row:row.update(sourceChannel="google-cx"))
        request = "Please book a technician for my television on 2099-02-11 at 10 AM."
        await desk.input_text(sid, request, "cx-2")
        receipt = await desk.book_requested_visit(sid, {"slot":SLOT, "appliance":"television"}, "cx-2", request)
    assert receipt["success"] and receipt["bookingVerified"] and receipt["messageId"] == "customer-message"
    assert receipt["workspaceStatus"] == "pending" and (await store.get(sid))["_visitWork"]["state"] == "queued"
    assert counts == {"book_dispatch":1, "send_receipt":1}
    assert enqueued.await_count == 1 + int(first_enqueue_fails)
    worker = Desk(store)
    assert await worker.finish_visit_paperwork(sid) == {"status":"complete"}
    assert await worker.finish_visit_paperwork(sid) == {"status":"complete"}
    assert counts == {n:1 for n in ("book_dispatch", "send_receipt", "send_dispatch", "publish_visit_reference",
                                    "append_ledger", "create_service_document", "generate_slides")}


async def test_phone_route_submission_is_replay_safe_and_never_claims_undelivered_mail(monkeypatch):
    store = MemoryStore()
    desk = PhoneDesk(store)
    call = PhoneCall(desk, "carrier-integrated-test", "", "1")
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "receipt-queue")
    submit = AsyncMock()
    monkeypatch.setattr(phone_runtime, "enqueue_handoff", submit)
    first = await call.caller_turn("6", "")
    assert first["reference"] and first["priority"] == "urgent" and first["callerConnected"]
    assert first["routing"] == "pending" and not first["customerAlertAccepted"] and not first["supervisorAlertAccepted"]
    call.turn = "2"
    await call.caller_turn("Could you repeat the reference?", "")
    assert submit.await_count == 1
    call.turn = "3"
    goodbye = await call.caller_turn("Thank you, appreciate the help, bye", "")
    assert goodbye["endRequested"] and len(submit.await_args_list) == 2
    assert submit.await_args_list[-1].args == (call.sid, "close", "final")
    await call.end()
    assert submit.await_count == 2


@pytest.mark.parametrize(("reason", "expected"), [("MANUAL_REQUEST", "NEEDS-ACTION"), ("SERVICE_COMPLETE", "COMPLETED")])
async def test_unscheduled_phone_case_calendar_and_web_mime_parity(monkeypatch, reason, expected):
    messages = []
    async def sent(_, msg):
        messages.append(msg)
        return {"messageId":"provider-receipt"}
    monkeypatch.setattr(mail, "send_message", sent)
    monkeypatch.setenv("ZENDESK_SUBDOMAIN", "example")
    ctx = {"customerUid":"owner", "customerProfile":{"uid":"owner", "name":"Test", "email":"test@example.invalid"},
           "_fixed":expected == "COMPLETED"}
    case = {"reference":"ESC-DEMO00000001", "reason":reason, "route":"Supervisor", "dispatches":[
        {"name":"zendesk", "reason":reason, "success":True, "data":{"ticketingMode":"FIRESTORE NATIVE"}}]}
    for channel in (None, "web", "google-cx"):
        await mail.send_customer_escalation(SimpleNamespace(client=None), "session", case,
                                            {**ctx, **({"sourceChannel":channel} if channel else {})})
    baseline, web, phone = messages
    def semantic(msg):
        bodies = [(p.get_content_type(), p.get_filename(), p.get_content()) for p in msg.walk() if not p.is_multipart()]
        headers = [(k, v) for k,v in msg.items() if k not in {"Content-Type", "MIME-Version"}]
        return headers, bodies
    assert semantic(web) == semantic(baseline)
    assert semantic(phone)[0] == semantic(web)[0]
    assert semantic(phone)[1][:-1] == semantic(web)[1]
    assert phone["To"].addresses[0].addr_spec == "test@example.invalid"
    assert [a.addr_spec for a in phone["Cc"].addresses] == [mail.OPERATIONS_CC, "support@example.zendesk.com"]
    attachment = list(phone.iter_attachments())[-1]
    ics = attachment.get_payload(decode=True).decode("ascii")
    assert attachment.get_content_type() == "text/calendar" and attachment.get_filename().endswith(".ics")
    assert "BEGIN:VTODO" in ics and "STATUS:" + expected in ics and "BEGIN:VEVENT" not in ics and "DTSTART" not in ics
    assert any(p.get_filename().endswith("-service-summary.txt") for p in web.iter_attachments())


async def test_phone_only_guest_cannot_schedule_an_inaccessible_portal_ring(monkeypatch):
    from backend import phone
    store = MemoryStore()
    call = PhoneCall(PhoneDesk(store), "guest-telephone-session", "", "1")
    await call.start()
    await store.update(call.sid, lambda row:row.update(customerUid="guest", customerProfile={"uid":"guest", "phoneOnly":True}))
    execute = AsyncMock()
    monkeypatch.setattr(phone, "execute_voice_callback", execute)
    spoken = await call.caller_turn("Please call me in two minutes about my refrigerator.", "")
    assert spoken["callbackError"] == "portal_account_required"
    direct = await call.schedule_callback("in two minutes", "refrigerator", "cooling", "en")
    assert direct["reasonCode"] == "portal_account_required"
    execute.assert_not_awaited()


async def test_delayed_optional_thread_read_falls_back_to_one_real_customer_mail(monkeypatch):
    import asyncio
    from backend.tests.test_customer_operations import PROFILE, SLOT
    from vylkor_mcp.zendesk import Zendesk
    from vylkor_mcp import zendesk
    monkeypatch.setattr(zendesk, "enabled", lambda:True)
    monkeypatch.setattr(mail, "PHONE_THREAD_TIMEOUT", 0.01)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("ZENDESK_SUBDOMAIN", "example")
    async def stalled(*_):
        await asyncio.Event().wait()
    monkeypatch.setattr(Zendesk, "mail_thread", stalled)
    sent = []
    async def deliver(_, msg):
        sent.append(msg)
        return {"messageId":"accepted-customer"}
    monkeypatch.setattr(mail, "send_message", deliver)
    def success(name, result, arguments=None):
        return {"tool":name, "success":True, "payload":{"result":result, "arguments":arguments or {}}}
    ticket = "VKT-EXAMPLE"
    actions = [success("create_ticket", {"ticketId":ticket}, {"appliance":"fan", "issue":"Noisy"}),
               success("book_dispatch", {"eventId":"event", "htmlLink":"https://calendar.example.invalid/event",
                                         "ticketId":ticket, "slot":SLOT}),
               success("sync_zendesk_booking", {"zendeskTicketId":"42", "zendeskTenant":"example"})]
    state = {"customerUid":PROFILE["uid"], "customerProfile":PROFILE, "sourceChannel":"google-cx", "actions":actions}
    result = await asyncio.wait_for(mail.send_booking_mail(SimpleNamespace(client=None), "phone-session",
                    {"ticketId":ticket, "slot":SLOT}, state, specialist=False), timeout=0.5)
    assert result["messageId"] == "accepted-customer" and len(sent) == 1
    assert sent[0]["To"].addresses[0].addr_spec == PROFILE["email"]
    assert [a.addr_spec for a in sent[0]["Cc"].addresses] == [mail.OPERATIONS_CC, "support@example.zendesk.com"]
    assert {part.get_content_type() for part in sent[0].iter_attachments()} == {"text/calendar", "text/plain"}


async def test_guest_previews_live_calendar_and_active_holds_without_disclosing_or_reserving(monkeypatch):
    from datetime import datetime, timedelta
    from backend import visit_slots
    from backend.phone_runtime import LiveTools
    from vylkor_mcp.common import IST
    from backend.service import DeskError
    day = (datetime.now(IST) + timedelta(days=2)).date()
    def at(hr):
        return datetime.fromisoformat(f"{day.isoformat()}T{hr:02}:00:00+05:30")
    async def busy(self, low, high):
        assert low == at(0) and high == at(0) + timedelta(days=1)
        return [(at(10).timestamp(), at(11).timestamp())]
    monkeypatch.setattr(LiveTools, "dispatch_busy", busy)
    store = MemoryStore()
    key = ("vylkor_dispatch_slots", visit_slots.schedule_key())
    store.resources[key] = {"visits":[
        {"sessionId":"private-occupied-session", "start":at(11).timestamp(), "end":at(12).timestamp(),
         "holdUntil":datetime.now(IST).timestamp() + 600},
        {"sessionId":"private-expired-session", "start":at(12).timestamp(), "end":at(13).timestamp(),
         "holdUntil":datetime.now(IST).timestamp() - 5}]}
    original = deepcopy(store.resources)
    call = PhoneCall(PhoneDesk(store), "anonymous-service-times", "", "1")
    turn = await call.caller_turn(f"What technician visit slots are available on {day}?", "")
    assert turn["requestedAvailabilityDate"] == day.isoformat()
    before = await store.get(call.sid)
    # The caller's recorded date wins even when the model proposes a different date.
    reply = await call.action("get_available_visit_slots", {"date":"2099-01-06"})
    assert set(reply) == {"status", "date", "timezone", "held", "slots"}
    assert reply["date"] == day.isoformat() and not reply["held"] and reply["timezone"] == "Asia/Kolkata"
    returned = {s["slot"] for s in reply["slots"]}
    assert at(10).isoformat() not in returned and at(11).isoformat() not in returned and at(12).isoformat() in returned
    assert "private" not in str(reply) and all(set(s) == {"slot", "localTime"} for s in reply["slots"])
    assert store.resources == original and await store.get(call.sid) == before
    with pytest.raises(DeskError, match="Verify"):
        await call.action("book_service_visit", {"slot":at(12).isoformat(),"appliance":"fan"})
    call.turn = "2"
    direct = await call.caller_turn(f"Book the available technician visit on {day} at 12 PM.", "")
    assert "requestedAvailabilityDate" not in direct
    with pytest.raises(DeskError, match="future day"):
        await call.action("get_available_visit_slots", {"date":day.isoformat()})
    call.turn = "3"
    chat = await call.caller_turn("I have a fan that makes noise.", "")
    assert "requestedAvailabilityDate" not in chat


async def test_anonymous_slot_preview_never_invents_availability_if_calendar_fails(monkeypatch):
    from backend.phone_runtime import LiveTools
    from backend.service import DeskError
    from vylkor_mcp.common import ToolError
    store = MemoryStore()
    call = PhoneCall(PhoneDesk(store), "unavailable-service-times", "", "1")
    await call.caller_turn("What times are available for a technician tomorrow?", "")
    checker = AsyncMock(side_effect=ToolError("Calendar read unavailable"))
    monkeypatch.setattr(LiveTools, "dispatch_busy", checker)
    with pytest.raises(DeskError, match="could not confirm"):
        await call.action("get_available_visit_slots", {"date":"tomorrow"})
    checker.assert_awaited_once()
    assert not any(k[0] == "vylkor_dispatch_slots" for k in store.resources)


@pytest.mark.parametrize(("spoken","expected"), [
    ("I have a home appliance issue.", "1"), ("Track my existing complaint.", "2"), ("Book a technical visit.", "3"),
    ("Smart diagnosis and soft reset.", "4"), ("Connect me to a technical specialist.", "5"),
    ("Connect me to a supervisor.", "6"), ("Repeat the options menu.", "7"),
])
async def test_seven_spoken_choices_route_and_retain_the_actual_customer_words(spoken, expected):
    store = MemoryStore()
    call = PhoneCall(PhoneDesk(store), "spoken-native-" + expected, "", "1")
    receipt = await call.caller_turn(spoken, "")
    s = await store.get(call.sid)
    assert receipt["selectedOption"] == expected and s["serviceMenu"]["option"] == expected
    assert [t["text"] for t in s["transcript"] if t["speaker"]=="caller"] == [spoken]
    if expected in {"1","2","3","4","7"}:
        assert not s.get("escalation") and not s["actions"]


@pytest.mark.parametrize(("text","expected"), [
    ("in the afternoon", "afternoon"), ("शाम को", "evening"), ("காலை நேரம்", "morning"),
    ("మధ్యాహ్నం", "afternoon"), ("ಸಂಜೆ", "evening"), ("anything except the morning", "except_morning"),
    ("सुबह नहीं", "except_morning"), ("సాయంత్రం వద్దు", "except_evening"),
    ("not morning, afternoon instead", "afternoon"), ("at midnight", "night"),
])
def test_requested_phone_period(text, expected):
    from backend.phone_periods import requested_daypart
    assert requested_daypart(text).label == expected


@pytest.mark.parametrize("verified", [True, False])
async def test_afternoon_slots_filter_before_limiting_or_reserving_and_distinguish_empty_period(monkeypatch, verified):
    from datetime import datetime, timedelta
    from backend.phone_runtime import LiveTools
    from backend import visit_slots
    from vylkor_mcp.common import IST
    day = (datetime.now(IST) + timedelta(days=2)).date()
    def at(hr):
        return datetime.fromisoformat(f"{day.isoformat()}T{hr:02}:00:00+05:30")
    monkeypatch.setattr(LiveTools, "dispatch_busy", AsyncMock(return_value=[(at(15).timestamp(),at(16).timestamp())]))
    store = MemoryStore()
    call = PhoneCall(PhoneDesk(store), "daypart-test", "", "1")
    await call.start()
    if verified:
        await store.update(call.sid, lambda d:d.update(customerUid="known",customerProfile={"uid":"known","email":"known@example.invalid"}))
    await call.caller_turn(f"Which technician visit slots are available on {day} in the afternoon?", "")
    reply = await call.action("get_available_visit_slots", {"date":day.isoformat()})
    assert reply["requestedPeriod"] == "afternoon" and reply["held"] is verified
    assert [t["localTime"] for t in reply["slots"]] == ["12:00 PM","1:00 PM","2:00 PM","4:00 PM"]
    if verified:
        booked=(await store.get(call.sid))["_availableVisits"]
        held=store.resources["vylkor_dispatch_slots",visit_slots.schedule_key()]["visits"]
        assert [r["slot"] for r in booked["slots"]] == [r["slot"] for r in reply["slots"]]
        assert {r["start"] for r in held} == {at(h).timestamp() for h in (12,13,14,16)}
    else:
        assert ("vylkor_dispatch_slots",visit_slots.schedule_key()) not in store.resources
    call.turn="2"
    await call.caller_turn("At night instead please.", "")
    none=await call.action("get_available_visit_slots", {"date":day.isoformat()})
    assert not none["slots"] and none["status"]=="no_slots" and none["requestedPeriod"]=="night"
    assert none["reasonCode"]=="no_slots_in_requested_period"


@pytest.mark.parametrize(("operation","words"), [
    ("diagnose","Please read the live sensor readings from my fan."),
    ("soft_reset","Please soft reset my connected fan."),
])
async def test_followup_caller_can_authorize_their_device_without_changing_web_or_takeover_policy(monkeypatch, operation, words):
    from backend.service import DeskError
    monkeypatch.setenv("VYLKOR_CONNECTORS","live")
    store=MemoryStore()
    desk=PhoneDesk(store)
    phone=PhoneCall(desk,"continuing-phone-device-"+operation,"","1")
    await phone.start()
    await store.update(phone.sid,lambda d:d.update(customerUid="owner",customerProfile={"uid":"owner","email":"owner@example.invalid"}))
    await phone.caller_turn("5","")
    phone.turn="2"
    await phone.caller_turn(words,"")
    state=await store.get(phone.sid)
    request={"appliance":"air cooler and fans","operation":operation}
    caller_id="cx-2-diagnose_or_reset_appliance"
    shared=Desk(store)
    with pytest.raises(DeskError,match="paused"):
        shared._authorize_agent_tool(state,"diagnose_or_reset_appliance",request,caller_id)
    for patch in ({"agent_state":"MUTING_FOR_HUMAN"},{"agent_state":"INACTIVE_HUMAN_CONFERENCE"},
                  {"_phoneEnded":True},{"status":"supervisor"},{"risks":[{"kind":"safety"}]},
                  {"escalation":{**state["escalation"],"reason":"HIGH_VALUE_REFUND"}},
                  {"escalation":{**state["escalation"],"status":"accepted"}},
                  {"escalation":{**state["escalation"],"callerConnected":False}},{"sourceChannel":"web"}):
        with pytest.raises(DeskError):
            desk._authorize_agent_tool({**state,**patch},"diagnose_or_reset_appliance",request,caller_id)
    with pytest.raises(DeskError):
        desk._authorize_agent_tool(state,"diagnose_or_reset_appliance",{**request,"appliance":"television"},caller_id)
    with pytest.raises(DeskError):
        desk._authorize_agent_tool(state,"diagnose_or_reset_appliance",request,"cx-1-diagnose_or_reset_appliance")
    async def provider(_,sid,name,args,doc):
        assert doc["sourceChannel"]=="google-cx" and doc["customerUid"]=="owner" and args==request
        return {"name":name,"provider":"test telemetry","success":True,"status":"success","externalId":"ack",
                "timestamp":doc["updatedAt"],"operation":operation,"resetVerified":operation=="soft_reset"}
    monkeypatch.setattr(PhoneDesk, "_run_provider",provider)
    response=await phone.action("diagnose_or_reset_appliance",request)
    assert response["success"] and response["operation"]==operation


async def test_phone_callback_ignores_quoted_agent_clock_in_ces_goodbye_and_replays_one_generation(monkeypatch):
    from datetime import datetime
    from backend import callbacks

    monkeypatch.delenv("VYLKOR_FCR_TASK_QUEUE", raising=False)
    store = MemoryStore()
    desk = PhoneDesk(store)
    call = PhoneCall(desk, "phone-sideband-callback", "", "1")
    await call.start()
    profile = {"uid":"s", "email":"s@example.invalid", "name":"Sample", "phone":"+12025550120"}
    store.resources["users", "s"] = profile
    await store.update(call.sid, lambda d: d.update(customerUid="s", customerProfile=profile))
    calendar = AsyncMock(return_value={"calendarUrl":"https://calendar.google.com/example"})
    send = AsyncMock(return_value={"messageId":"mail-receipt"})
    queue = AsyncMock(return_value={"task":"task-receipt"})
    monkeypatch.setattr(callbacks, "calendar", calendar)
    monkeypatch.setattr(callbacks, "enqueue", queue)
    monkeypatch.setattr(callbacks, "notify", send)
    phrase = "Please schedule a callback to my portal in three minutes and email me a join link."
    first = await call.caller_turn(phrase, "")
    receipt = first["callbackReceipt"]
    assert datetime.fromisoformat(receipt["slot"]).second == 0
    replay = await call.schedule_callback(receipt["slot"], "fan", "Follow-up", "en")
    assert replay["externalId"] == receipt["id"]
    call.turn = "2"
    goodbye = "Thank you for your help. Goodbye."
    sideband = (" <context>agent speaking was interrupted. user only heard 'Your callback has been scheduled "
                "for today at 04:44 PM India Standard Time. The portal will ring' in the last agent response.</context>")
    last = await call.caller_turn(goodbye + sideband, "")
    assert last["endRequested"] and "callbackReceipt" not in last
    state = await store.get(call.sid)
    assert [t["text"] for t in state["transcript"] if t["speaker"] == "caller"][-1] == goodbye
    callback = store.resources[callbacks.CALLBACKS, receipt["id"]]
    assert callback["generation"] == 1 and callback["_effects"]["confirmation-1"]["state"] == "done"
    assert calendar.await_count == queue.await_count == send.await_count == 1


@pytest.mark.parametrize(("words", "allowed"), [
    ("I explicitly authorize a soft reset. Please restart my test fan browser telemetry collector now.", True),
    ("I explicitly authorize a soft reset of my fan telemetry collector.", True),
    ("I heard it can be restarted. Do not restart my telemetry collector.", False),
    ("Can you explain the soft reset? I did not authorize restarting my telemetry collector.", False),
    ("I explicitly authorize a soft reset. Please restart my telemetry collector if the fan starts.", False),
    ("I explicitly authorize a soft reset. Please restart my password now.", False),
    ("I explicitly authorize a soft reset. Please restart my fan motor now.", False),
    ("I explicitly authorize a soft reset. Please restart my telemetry collector. Actually, cancel.", False),
])
async def test_phone_multi_sentence_reset_requires_safe_caller_authorization_at_provider(monkeypatch, words, allowed):
    from backend import devices
    from vylkor_mcp.common import ToolError

    category = "air cooler and fans"
    monkeypatch.setattr(devices, "binding", lambda *_: None)
    monkeypatch.setattr(devices, "fresh", lambda row: bool(row))
    monkeypatch.setattr(devices, "read", AsyncMock(return_value={"owner":"sample"}))
    acknowledged = AsyncMock(return_value={"operation":"soft_reset","resetVerified":True})
    monkeypatch.setattr(devices, "execute_command", acknowledged)
    request = {"appliance":category, "operation":"soft_reset"}
    state = {"customerUid":"sample", "transcript":[{"speaker":"caller","text":words}]}
    if allowed:
        proof = await devices.diagnose_or_reset(MemoryStore(), {**state,"sourceChannel":"google-cx"}, request, "session")
        assert proof["resetVerified"]
        with pytest.raises(ToolError, match="explicitly"):
            await devices.diagnose_or_reset(MemoryStore(), {**state,"sourceChannel":"google-cx","risks":["safety"]}, request, "session")
        acknowledged.assert_awaited_once()
    else:
        with pytest.raises(ToolError, match="explicitly"):
            await devices.diagnose_or_reset(MemoryStore(), {**state,"sourceChannel":"google-cx"}, request, "session")
        acknowledged.assert_not_awaited()
    with pytest.raises(ToolError, match="explicitly"):
        await devices.diagnose_or_reset(MemoryStore(), {**state,"sourceChannel":"web"}, request, "session")
