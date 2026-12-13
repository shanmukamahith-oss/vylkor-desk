from collections import Counter
from copy import deepcopy
from email import message_from_bytes, policy
import base64
import json

import httpx
import pytest

from backend.service import Desk, DeskError
from backend.storage import MemoryStore
from vylkor_mcp import ToolError, ToolHub
from vylkor_mcp.common import public_ref
from vylkor_mcp.mail import booking_message

SLOT = "2099-02-11T10:00:00+05:30"
PROFILE = {"uid":"sub-10","email":"owner@example.invalid","name":"Nila Kumar","phone":"+12025550161",
           "address":{"line1":"7","street":"Lake Street","landmark":"North Gate","city":"Chennai","state":"Tamil Nadu","pincode":"600010"},
           "location":{"lat":13.1,"lng":80.2},"updatedAt":"2026-12-06"}


class Records(MemoryStore):
    name="firestore"


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS","live")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID","test-dispatch")
    monkeypatch.setenv("PUBLIC_BASE_URL","https://service.example.invalid")
    monkeypatch.setenv("GOOGLE_PROOF_FOLDER_ID","public-proof")
    monkeypatch.setenv("GOOGLE_SHEET_ID","ledger")
    monkeypatch.setenv("GOOGLE_SLIDES_ID","week")
    monkeypatch.setenv("GOOGLE_DISPATCH_TO","field@example.invalid")
    store=Records()
    store.resources["users",PROFILE["uid"]]=deepcopy(PROFILE)
    return Desk(store)


async def prepare(desk):
    sid=(await desk.create(customer_profile=PROFILE))["id"]
    await desk.message(sid,"My TV has no display.")
    await desk.message(sid,"The power light is on. I can hear sound.")
    await desk.message(sid,"I still cannot see the menu. Book a specialist visit for 2099-02-11 at 10 AM.")
    return sid


@pytest.mark.parametrize(("fail_doc","fail_mirror"),[(False,False),(True,False),(False,True)])
async def test_end_to_end_customer_booking_lookup_and_parallel_mails(desk,monkeypatch,fail_doc,fail_mirror):
    attempts=Counter()
    messages={}
    async def verify(self,name,args,sid):
        attempts[name]+=1
        if name=="book_dispatch":
            return {"eventId":"calendar11","ticketId":args["ticketId"],"slot":args["slot"],"htmlLink":"https://www.google.com/calendar/event?eid=verified"}
        if name=="publish_visit_reference":
            if fail_mirror:
                raise ToolError("Public link unavailable.")
            return {"eventId":"public-reference-day","url":"https://www.google.com/calendar/event?eid=publicopaque"}
        if name=="append_ledger":
            return {"updatedRange":"Service!A3:D3","rowNumber":3,"url":"https://docs.google.com/spreadsheets/d/ledger/edit#gid=0"}
        if name=="generate_slides":
            return {"presentationId":"week","url":"https://docs.google.com/presentation/d/week/edit"}
        if name=="create_service_document":
            if fail_doc:
                raise ToolError("Document needs reconciliation.")
            return {"documentId":"doc11","url":"https://docs.google.com/document/d/doc11/edit",
                    "policySource":{"url":"https://docs.google.com/document/d/tv-procedure/edit"}}
        assert name in {"send_receipt","send_dispatch"}
        def provider(req):
            msg=message_from_bytes(base64.urlsafe_b64decode(json.loads(req.content)["raw"]),policy=policy.default)
            messages[name]=msg
            return httpx.Response(200,json={"id":"accepted-"+name})
        monkeypatch.setenv("GOOGLE_WORKSPACE_ACCESS_TOKEN","test-transport")
        return await original(ToolHub(context=self.context,transport=httpx.MockTransport(provider)),name,args,sid)
    original=ToolHub.execute
    monkeypatch.setattr(ToolHub,"execute",verify)
    sid=await prepare(desk)
    state=await desk.store.get(sid)
    assert "Chennai" in state["transcript"][-1]["text"] and PROFILE["phone"][-4:] in state["transcript"][-1]["text"]
    assert not attempts
    with pytest.raises(DeskError,match="agreement"):
        await desk.invoke(sid,"book_service_visit",{"appliance":"television","slot":SLOT})
    await desk.message(sid,"Yes please book it.")
    state=await desk.store.get(sid)
    result=next(a["payload"]["result"] for a in state["actions"] if a["tool"]=="book_service_visit")
    assert result["bookingVerified"] and result["success"] and result["workspaceToolMs"]>=0
    tid=result["ticketId"];ref=public_ref(sid)
    assert (await desk.store.public_visit(ref))=={"reference":ref,"slot":SLOT,"status":"scheduled"}
    history=await desk.store.read_customer_records(PROFILE["uid"])
    assert {r["kind"] for r in history}=={"booking","ticket"} and all(r["ticketId"]==tid for r in history)
    later=(await desk.create(customer_profile=PROFILE))["id"]
    lookup=await desk.invoke(later,"get_ticket_status",{"ticket_id":tid})
    assert lookup["found"] and "scheduled" in lookup["confirmation"] and lookup["externalId"]==tid
    other=(await desk.create(customer_profile={**PROFILE,"uid":"another","email":"another@example.invalid"}))["id"]
    assert (await desk.invoke(other,"get_ticket_status",{"ticket_id":tid}))["found"] is False
    assert not (await desk.invoke(other,"get_ticket_status",{"user_email":PROFILE["email"]}))["success"]
    same=await desk.invoke(sid,"book_service_visit",{"appliance":"television","slot":SLOT})
    assert same["ticketId"]==tid and all(v==1 for v in attempts.values())
    assert ("create_service_document" in result["optionalIssues"]) is fail_doc
    assert ("publish_visit_reference" in result["optionalIssues"]) is fail_mirror
    customer, field=messages["send_receipt"],messages["send_dispatch"]
    assert customer["To"]==PROFILE["email"] and field["To"]=="field@example.invalid"
    assert [addr.addr_spec for addr in customer["Cc"].addresses] == [
        "shanmukamahith@gmail.com", "support@hcltechnologies-17985.zendesk.com"]
    assert field["Cc"] == "shanmukamahith@gmail.com"
    html=customer.get_body(preferencelist=("html",)).get_content()
    if fail_mirror:
        assert "pending verification" in html.casefold() and "eid=publicopaque" not in html and result["status"]=="success"
    else:
        assert "Public Calendar event" in html and "eid=publicopaque" in html
    for needle in ("Nila Kumar","Lake Street","+12025550161","Chennai","television","2099",ref,tid,"calendar.google.com/calendar/render?",
                   "drive.google.com/drive/folders/public-proof","presentation/d/week","spreadsheets/d/ledger","https://www.google.com/maps/search/","event?eid=verified"):
        assert needle in html
    ics,summary=list(customer.iter_attachments())
    assert summary.get_filename()==tid+"-service-summary.txt" and PROFILE["phone"] in summary.get_content()
    assert customer["From"].addresses[0].addr_spec=="shanmukamahith@gmail.com"
    assert ics.get_filename().endswith(".ics")
    assert b"DTSTART:20990211T043000Z" in ics.get_payload(decode=True)
    assert field["Subject"].startswith("[VYLKOR DISPATCH]") and "tel:+12025550161" in field.get_body(preferencelist=("html",)).get_content()
    assert ("tv-procedure" in field.get_body(preferencelist=("html",)).get_content()) is (not fail_doc)
    assert ("doc11" in html) is (not fail_doc)


async def test_changed_profile_requires_new_agreement_before_any_provider_write(desk):
    sid=await prepare(desk)
    desk.store.resources["users",PROFILE["uid"]]["phone"]="+12025550162"
    result=await desk.message(sid,"Yes please book.")
    assert "profile changed" in result["transcript"][-1]["text"]
    assert not any(a["tool"]=="book_service_visit" for a in result["actions"])
    offer=await desk.invoke(sid,"prepare_service_visit",{"appliance":"television","slot":SLOT})
    assert desk.store.resources["users", PROFILE["uid"]]["phone"][-4:] in offer["confirmation"]


async def test_first_contact_fix_observed_only_after_troubleshooting(desk):
    sid=(await desk.create(customer_profile=PROFILE))["id"]
    q=await desk.message(sid,"My TV has no display.")
    assert "standby light" in q["transcript"][-1]["text"]
    q=await desk.message(sid,"The standby light is on and the selected input is HDMI 3.")
    assert "select the input" in q["transcript"][-1]["text"]
    assert not (await desk.invoke(sid,"record_first_contact_fix",{"appliance":"television","resolution":"Fixed"}))["success"]
    q=await desk.message(sid,"It works now.")
    assert q["status"]=="completed" and q["actions"][-1]["success"]
    m=await desk.metrics("live",fresh=True)
    assert m["firstContactFixPct"]==100 and m["completed"]==1


async def test_overlapping_calendar_claims_are_serialized(desk):
    await desk._reserve_slot("a",SLOT)
    await desk._reserve_slot("a",SLOT)
    with pytest.raises(ToolError,match="overlaps"):
        await desk._reserve_slot("b",SLOT.replace("10:00","10:30"))
    await desk._reserve_slot("b",SLOT.replace("10:00","11:00"))


async def test_weekly_deck_refresh_observes_current_metrics_and_deduplicates_same_tool_call(desk,monkeypatch):
    writes=[]
    async def deck_provider(self,name,args,sid):
        assert name=="generate_slides"
        writes.append(args["metrics"]["completed"])
        return {"presentationId":"weekly-report","url":"https://docs.google.com/presentation/d/weekly-report/edit"}
    monkeypatch.setattr(ToolHub,"execute",deck_provider)
    sid=(await desk.create(customer_profile=PROFILE))["id"]
    first=await desk.invoke(sid,"generate_slides",{},call_id="first")
    same=await desk.invoke(sid,"generate_slides",{},call_id="first")
    assert same==first and writes==[0]
    second=(await desk.create(customer_profile=PROFILE))["id"]
    await desk.message(second,"My TV has no display.")
    await desk.message(second,"The menu appears on another input.")
    await desk.message(second,"It works now.")
    refreshed=await desk.invoke(sid,"generate_slides",{},call_id="deliberate-refresh")
    assert refreshed["success"] and refreshed["metrics"]["completed"]==1 and writes==[0,1]


@pytest.mark.asyncio
async def test_latest_booking_preserves_type_among_newer_unrelated_cases(desk):
    owner = PROFILE["uid"]
    store = desk.store
    store.resources["bookings","VD-OLDER"] = {"customerUid":owner, "reference":"VD-OLDER", "ticketId":"VKT-OLDER", "status":"scheduled",
                                            "slot":SLOT, "queue":"Technical Specialist Dispatch", "updatedAt":"2035-01-01"}
    store.resources["tickets","VKT-OLDER"] = {"customerUid":owner, "ticketId":"VKT-OLDER", "state":"open",
                                              "latestUpdate":"Specialist confirmed access.", "updatedAt":"2035-01-02"}
    for index in range(105):
        key = f"VKT-NEW{index}"
        store.resources["tickets",key] = {"customerUid":owner, "ticketId":key, "state":"open", "updatedAt":"2035-02-01"}
    session = (await desk.create(customer_profile=PROFILE))["id"]
    response = await desk.message(session,"What happened to my last booking?")
    result = response["actions"][-1]["payload"]["result"]
    assert result["found"] and result["externalId"] == "VKT-OLDER"
    assert "scheduled" in result["confirmation"] and "Specialist confirmed access." in result["confirmation"]
    assert {r["ticketId"] for r in result["records"]} == {"VKT-OLDER"}
    exact = await desk.invoke(session,"get_ticket_status",{"ticket_id":"VKT-NEW0"})
    assert exact["found"] and "Assigned to" not in exact["confirmation"]


async def test_direct_visit_awaits_paperwork_and_keeps_one_recovery_job(desk, monkeypatch):
    import backend.service as service
    from unittest.mock import AsyncMock
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "demo-receipts")
    enqueued = AsyncMock()
    monkeypatch.setattr(service, "enqueue_receipt", enqueued)
    names = []
    async def run(self, name, args, sid):
        names.append(name)
        return {
            "book_dispatch": {"eventId":"calendar-visit", "ticketId":args.get("ticketId"), "slot":args.get("slot"),
                              "url":"https://calendar.example.invalid/visit"},
            "publish_visit_reference": {"eventId":"reference", "url":"https://calendar.example.invalid/ref"},
            "append_ledger":{"rowNumber":5, "updatedRange":"Service!A5:F5"},
            "create_service_document":{"documentId":"report"},
            "generate_slides":{"presentationId":"week"},
            "send_dispatch":{"messageId":"dispatch"},
            "send_receipt":{"messageId":"receipt"}
        }[name]
    monkeypatch.setattr(ToolHub, "execute", run)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    text = "Please book a technician for my television on 2099-02-11 at 10 AM."
    await desk.input_text(sid, text, "customer-request")
    receipt = await desk.book_requested_visit(sid, {"slot":"2001-02-11T15:00:00+05:30", "appliance":"television"},
                                              "customer-request", text)
    assert receipt["bookingVerified"] and receipt["workspaceStatus"] == "complete" and receipt["slot"] == SLOT
    assert names[0] == "book_dispatch" and receipt["messageId"] == "receipt" and receipt["dispatchMessageId"] == "dispatch"
    enqueued.assert_awaited_once_with(sid, "demo-receipts", visit_work=True)
    await desk.store.update(sid, lambda doc: doc.update(status="completed"))
    assert await desk.finish_visit_paperwork(sid) == {"status":"complete"}
    assert await desk.finish_visit_paperwork(sid) == {"status":"complete"}
    assert set(names) == {"book_dispatch", "publish_visit_reference", "append_ledger", "create_service_document",
                          "generate_slides", "send_dispatch", "send_receipt"} and len(names) == 7
    current = await desk.store.get(sid)
    assert current["_visitWork"]["state"] == "complete" and current["finalConfirmation"]["messageId"] == "receipt"
    with pytest.raises(DeskError):
        await desk.invoke(sid, "send_receipt", {"ticketId":"some-other-ticket", "slot":SLOT},
                          _within_booking=True, _receipt_work=True)


@pytest.mark.parametrize("kind", ["calendar", "dispatch_claim", "uncertain_write"])
async def test_occupied_then_different_visit_in_same_call(desk, monkeypatch, kind):
    from vylkor_mcp.common import SlotUnavailable
    attempts = Counter()
    attempted_slots = []
    async def provider(self, name, args, sid):
        attempts[name] += 1
        if name == "book_dispatch":
            attempted_slots.append(args["slot"])
            if args["slot"] == SLOT and kind == "calendar":
                raise SlotUnavailable("Calendar confirms another visit.")
            if kind == "uncertain_write":
                raise ToolError("Calendar write needs reconciliation.")
            return {"eventId":"verified-event", "ticketId":args["ticketId"], "slot":args["slot"],
                    "htmlLink":"https://calendar.google.com/verified"}
        if name == "send_receipt":
            return {"messageId":"accepted-customer-receipt"}
        raise ToolError("Optional connector unavailable.")
    monkeypatch.setattr(ToolHub, "execute", provider)
    if kind == "dispatch_claim":
        await desk._reserve_slot("other-customer", SLOT)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    async def request(hour, turn):
        text = f"Please book a technician for my ceiling fan on 2099-02-11 at {hour}."
        await desk.input_text(sid, text, turn)
        return await desk.book_requested_visit(sid, {"appliance":"ceiling fan"}, turn, text)
    first = await request("10 AM", "original")
    assert not first["success"]
    if kind == "uncertain_write":
        with pytest.raises(DeskError, match="already requested"):
            await request("5 PM", "alternative")
        assert attempted_slots == [SLOT] and not attempts["send_receipt"]
        query = "Which other times are free?"
        await desk.input_text(sid, query, "after-uncertainty")
        pending = await desk.available_visit_slots(sid, "tomorrow", "after-uncertainty", query)
        assert pending["status"] == "booking_needs_review" and pending["slots"] == [] and not pending["bookingVerified"]
        return
    assert first["errorCode"] == "slot_unavailable"
    second = await request("5 PM", "alternative")
    assert second["success"] and second["bookingVerified"] and second["slot"] == SLOT.replace("10:", "17:")
    assert attempts["send_receipt"] == 1 and "generate_slides" in second["optionalIssues"]
    assert (await desk.store.public_visit(public_ref(sid)))["slot"] == second["slot"]
    with pytest.raises(DeskError, match="already requested"):
        await request("12 PM", "second-appointment")
    assert attempts["send_receipt"] == 1


async def test_choices_read_busy_calendar_and_hold_selected_telugu_time(desk, monkeypatch):
    from datetime import datetime, timedelta
    from backend import visit_slots
    from vylkor_mcp.common import IST
    calls = []
    async def read_busy(sid, start, end):
        calls.append((sid, start, end))
        noon = start.replace(hour=12).timestamp()
        return [(noon, noon+3600)]
    monkeypatch.setattr(visit_slots, "busy_intervals", read_busy)
    day = datetime.now(IST).date() + timedelta(days=1)
    customer = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.message(customer, "My ceiling fan is not working.")
    offered = await desk.message(customer, "రేపు ఏ టైమ్ స్లాట్లు అందుబాటులో ఉన్నాయి?")
    reply = offered["transcript"][-1]["text"]
    assert "10:00 AM" in reply and "5:00 PM" in reply and "12:00 PM" not in reply and "7:00 PM" not in reply
    state = await desk.store.get(customer)
    assert state["_availableVisits"]["date"] == day.isoformat() and len(calls) == 1
    second = (await desk.create(customer_profile=PROFILE))["id"]
    text = "Which times are free tomorrow?"
    await desk.input_text(second, text, "other")
    other = await desk.available_visit_slots(second, "1990-01-01", "other", text)
    assert not {x["slot"] for x in other["slots"]} & {x["slot"] for x in state["_availableVisits"]["slots"]}
    async def provider(self, name, args, sid):
        if name == "book_dispatch":
            return {"eventId":"calendar-event", "slot":args["slot"], "ticketId":args["ticketId"],
                    "htmlLink":"https://calendar.google.com/verified"}
        if name == "send_receipt":
            return {"messageId":"gmail-receipt"}
        raise ToolError("Optional connector unavailable.")
    monkeypatch.setattr(ToolHub, "execute", provider)
    await desk.message(customer, "అయితే సరే, 10:00 కి బుక్ చేయండి.")
    booked = await desk.store.public_visit(public_ref(customer))
    assert booked["slot"] == day.isoformat() + "T10:00:00+05:30"
    query = "Which other times are free tomorrow?"
    await desk.input_text(customer, query, "after-booking")
    same_call = await desk.available_visit_slots(customer, day.isoformat(), "after-booking", query)
    assert same_call["status"] == "already_booked" and same_call["reference"] == public_ref(customer)
    assert same_call["slot"] == booked["slot"] and same_call["slots"] == [] and len(calls) == 2
    assert same_call["messageId"] == "gmail-receipt" and same_call["bookingVerified"]
    rows = desk.store.resources["vylkor_dispatch_slots", visit_slots.schedule_key()]["visits"]
    assert len([r for r in rows if r["sessionId"] == customer]) == 1
    later_offers = await visit_slots.offer(desk.store, "later-session", day, {"workingStart":"09:00","workingEnd":"18:00"},
                                           datetime.now(IST) + timedelta(minutes=12))
    assert "5:00 PM" in [r["localTime"] for r in later_offers["slots"]]
    assert "10:00 AM" not in [r["localTime"] for r in later_offers["slots"]]

async def test_inflight_booking_cannot_offer_a_second_appointment(desk):
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    text = "Which times are available tomorrow?"
    await desk.input_text(sid, text, "lookup")
    def start(record):
        record["actions"].append({"tool":"book_service_visit", "status":"Running", "payload":{"arguments":{"slot":SLOT}}})
    await desk.store.update(sid, start)
    receipt = await desk.available_visit_slots(sid, "tomorrow", "lookup", text)
    assert receipt["status"] == "booking_in_progress" and receipt["slot"] == SLOT
    assert not receipt["bookingVerified"] and receipt["slots"] == []
    assert not any(collection == "vylkor_dispatch_slots" for collection, _ in desk.store.resources)

async def test_telugu_declined_senior_call_then_first_attempt_held_regular_visit(desk, monkeypatch):
    from datetime import datetime, timedelta
    from backend import visit_slots
    from vylkor_mcp.common import IST
    async def free(*args):
        return []
    monkeypatch.setattr(visit_slots, "busy_intervals", free)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.message(sid, "My fan is not working.")
    await desk.message(sid, "రేపు టెక్నీషియన్ రావడానికి ఏ సమయాలు ఖాళీగా ఉన్నాయి?")
    text = ("సరే, నాకు సీనియర్ నుంచి ఫోన్ వద్దు. రేపు సాయంత్రం 5:00 గంటలకు మా పంకా కోసం సాధారణ టెక్నీషియన్ "
            "అపాయింట్‌మెంట్ బుక్ చేయండి. గమనికలో ఇది పరీక్ష మాత్రమే, నిజంగా ఎవరినీ పంపాల్సిన అవసరం లేదు అని రాయండి. "
            "సమయాన్ని కన్ఫర్మ్ చేయండి.")
    received = []
    async def provider(self, name, args, session_id):
        if name == "book_dispatch":
            received.append(args["slot"])
            return {"eventId":"reserved", "htmlLink":"https://calendar.google.com/verified", **args}
        if name == "send_receipt":
            return {"messageId":"accepted"}
        raise ToolError("Optional connector unavailable.")
    monkeypatch.setattr(ToolHub, "execute", provider)
    await desk.input_text(sid, text, "first-attempt")
    receipt = await desk.book_requested_visit(sid, {"appliance":"పంకా", "issue":"Test only, no field visit."}, "first-attempt", text)
    tomorrow = datetime.now(IST).date() + timedelta(days=1)
    assert receipt["bookingVerified"] and receipt["messageId"] == "accepted"
    assert received == [tomorrow.isoformat()+"T17:00:00+05:30"]
    assert not (await desk.store.get(sid))["escalation"]


@pytest.mark.parametrize("utterance", [
    "రేపు సాయంత్రం 5:00కి బుక్ చేయకండి. సీనియర్ నుంచి ఫోన్ వద్దు.",
    "సీనియర్ నుంచి ఫోన్ వద్దు. రేపు ఉదయం 10:00 ఖాళీగా లేకపోతే ఏమీ బుక్ చేయకండి.",
    "Don't ask a senior to call. Do not book a technician appointment tomorrow at 5 PM.",
    "Don't book a senior technician tomorrow at 5 PM. I want to talk about my fan.",
])
async def test_declining_the_visit_itself_is_still_respected(desk, utterance):
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.input_text(sid, utterance, "refused")
    with pytest.raises(DeskError, match="needs a request"):
        await desk.book_requested_visit(sid, {"appliance":"fan"}, "refused", utterance)
    assert not (await desk.store.get(sid))["actions"]


async def test_full_telugu_booking_turn_preserves_offered_hour_and_fault_snapshot(desk, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from vylkor_mcp.common import IST

    class RecordedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 13, 18, 55, tzinfo=IST).astimezone(tz)

    monkeypatch.setattr("backend.service.datetime", RecordedClock)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    text = ("తెలుగులో మాట్లాడండి. నా ఏసీకి శుక్రవారం, డిసెంబర్ 18వ తేదీ ఉదయం 10:00 గంటలకు టెక్నీషియన్ సందర్శన "
            "బుక్ చేయండి. ఇది వి3 పరీక్ష కోసం మాత్రమే, ఇంటికి రావాల్సిన అవసరం లేదు.")
    twin = {"deviceId":"QA-collector", "appliance":"AC", "faultCodes":["E4"], "voltageV":231,
            "powerWatts":42, "coilTempC":29, "observedAt":"2026-12-13T13:22:35Z"}
    slot = "2026-12-18T10:00:00+05:30"
    def arrange(doc):
        doc["_iotDevice"] = twin
        doc["_availableVisits"] = {"date":"2026-12-18", "holdExpiresAt":"2026-12-13T13:35:00+00:00",
            "slots":[{"slot":"2026-12-18T09:00:00+05:30"}, {"slot":slot}]}
        doc["transcript"] += [
            {"id":"offer", "speaker":"agent", "time":"2026-12-13T13:23:01Z", "text":
                "For Friday morning, December 18th, the available technician visit times are 9:00 AM and 10:00 AM. Which slot would you prefer?"},
            {"id":"customer-choice", "speaker":"caller", "time":"2026-12-13T13:25:06Z", "text":text}]
    await desk.store.update(sid, arrange)
    invoke = AsyncMock(return_value={"success":True})
    monkeypatch.setattr(desk, "invoke", invoke)
    await desk.book_requested_visit(sid, {"appliance":"AC"}, "customer-choice", text)
    invoke.assert_awaited_once_with(sid, "book_service_visit", {"appliance":"AC", "slot":slot}, call_id="customer-choice-book_service_visit")
    offer = (await desk.store.get(sid))["_visitOffer"]
    assert offer["authorizedTurn"] == "customer-choice" and offer["iotDevice"] == twin


@pytest.mark.parametrize(("spoken","expected_hours"), [
    ("अब हिंदी में बात कीजिए। सोमवार, 21 दिसंबर को सुबह एसी की जांच के लिए कौन से समय उपलब्ध हैं? अभी केवल समय बताइए।", [9,10,11]),
    ("ఏసీకి సోమవారం 21 డిసెంబర్ సాయంత్రం ఏ సమయాలు అందుబాటులో ఉన్నాయి?", [17]),
    ("Which times are available Monday December 21 in the evening except at night?", [17]),
])
async def test_web_availability_applies_actual_callers_window_before_holding_five_times(desk, monkeypatch, spoken, expected_hours):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from backend import visit_slots
    from vylkor_mcp.common import IST

    class RecordedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 13, 18, 55, tzinfo=IST).astimezone(tz)

    monkeypatch.setattr("backend.service.datetime", RecordedClock)
    monkeypatch.setattr(visit_slots, "busy_intervals", AsyncMock(return_value=[]))
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.input_text(sid, spoken, "period")
    await desk.store.update(sid, lambda d: d["transcript"][-1].update(time="2026-12-13T13:25:06Z"))
    receipt = await desk.available_visit_slots(sid, "2026-12-21", "period", spoken)
    held = (await desk.store.get(sid))["_availableVisits"]["slots"]
    assert receipt["slots"] == held and [datetime.fromisoformat(r["slot"]).hour for r in held] == expected_hours


async def test_full_morning_never_offers_afternoon_as_morning(desk, monkeypatch):
    from backend import visit_slots
    from vylkor_mcp.common import IST
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    spoken = "Which times are available tomorrow morning?"
    await desk.input_text(sid, spoken, "morning")
    async def morning_busy(sid, start, end):
        assert start.hour==9 and end.hour==12
        return [(start.timestamp(), end.timestamp())]
    monkeypatch.setattr(visit_slots, "busy_intervals", morning_busy)
    result = await desk.available_visit_slots(sid, "tomorrow", "morning", spoken)
    assert result["status"]=="no_slots" and result["slots"] == [] and result["requestedPeriod"]=="morning"
    assert result["reasonCode"]=="no_slots_in_requested_period"
    assert not (await desk.store.get(sid))["_availableVisits"]["slots"]
