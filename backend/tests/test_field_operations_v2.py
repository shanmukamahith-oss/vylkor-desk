import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from backend import callbacks, field_jobs, field_mail, field_ops
from backend.field_data import CALLBACKS, STAFF, email_key, role_for
from backend.guardrails import evaluate
from backend.service import Desk
from backend.storage import MemoryStore
from backend.supervisor import can_handle
from vylkor_mcp.common import public_ref
from vylkor_mcp.live import LiveTools
from vylkor_mcp.zendesk import ZendeskAccessUnavailable


def profile(uid="customer"):
    return {"uid":uid,"email":uid+"@example.invalid","name":"Anya","phone":"+12025550123",
            "address":{"line1":"Depot 7","city":"Chennai","state":"TN","pincode":"600001"}}


def future(hours=1):
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


@pytest.fixture
def desk():
    store=MemoryStore()
    store.resources["users","customer"]=profile()
    return Desk(store)


@pytest.fixture
def providers(monkeypatch):
    log=Counter()
    async def calendar(row,remove=False):
        log["cancel" if remove else "calendar"]+=1
        return {"calendarUrl":"https://calendar.example.invalid/"+row["id"]}
    async def tasks(row):
        log["task"]+=1
        return {"task":"callback-"+row["id"]}
    async def mail(row,ready):
        log["ready" if ready else "invite"]+=1
        return {"messageId":str(log)}
    monkeypatch.setattr(callbacks,"calendar",calendar)
    monkeypatch.setattr(callbacks,"enqueue",tasks)
    monkeypatch.setattr(callbacks,"notify",mail)
    return log


async def test_owned_callback_lifecycle_replay_stale_task_and_admission(desk,providers):
    body=callbacks.Appointment(slot=future(),appliance="AC",issue="fan noise",language="Telugu",requestId=str(uuid4()))
    first=await callbacks.schedule(desk.store,"customer",body)
    assert first==await callbacks.schedule(desk.store,"customer",body)
    i=first["id"]
    assert providers=={"calendar":1,"task":1,"invite":1}
    with pytest.raises(HTTPException,match="unavailable"):
        await callbacks.reschedule(desk.store,"someone-else",i,future(3))
    moved=await callbacks.reschedule(desk.store,"customer",i,future(2))
    assert moved["status"]=="scheduled" and providers["cancel"]==1
    assert (await callbacks.ring(desk.store,i,1))["status"]=="scheduled"
    with pytest.raises(HTTPException,match="not arrived"):
        await callbacks.ring(desk.store,i,2)
    await callbacks.ring(desk.store,i,None)
    await callbacks.ring(desk.store,i,None)
    assert providers["ready"]==1
    with pytest.raises(HTTPException,match="unavailable"):
        await callbacks.answer(desk,"other",i)
    answered=await callbacks.answer(desk,"customer",i)
    repeated=await callbacks.answer(desk,"customer",i)
    assert answered["id"]==repeated["id"] and answered["accessToken"]==repeated["accessToken"]
    persisted=await desk.store.get(answered["id"])
    assert persisted["_scheduledCallback"]["issue"]==body.issue and persisted["dialect"]=="TELUGU"
    assert "_scheduledCallback" not in answered and not persisted.get("_voiceClaim")
    assert desk.store.resources[CALLBACKS,i]["status"]=="ringing"
    await callbacks.connected_for_session(desk.store,persisted)
    assert desk.store.resources[CALLBACKS,i]["status"]=="answered"
    await desk.store.update(answered["id"], lambda d:d.update(status="active"))
    await desk.end_voice(answered["id"],answered["accessToken"])
    assert desk.store.resources[CALLBACKS,i]["status"]=="completed"


async def test_due_callback_recognized_only_after_verified_phone_pairing(desk,providers):
    body=callbacks.Appointment(slot=future(),appliance="TV",issue="display",language="Hindi",requestId="request-1")
    i=(await callbacks.schedule(desk.store,"customer",body))["id"]
    await callbacks.ring(desk.store,i,None)
    sid=(await desk.create(customer_profile=profile()))["id"]
    assert not await callbacks.due_for_phone(desk,"customer",sid)
    await desk.store.update(sid,lambda d:d.update(sourceChannel="google-cx"))
    assert not await callbacks.due_for_phone(desk,"other",sid)
    assert (await callbacks.due_for_phone(desk,"customer",sid))["id"]==i
    assert (await desk.store.get(sid))["_scheduledCallback"]["language"]=="HINDI"
    with pytest.raises(HTTPException):
        await callbacks.answer(desk,"customer",i)


async def test_callback_ambiguous_mail_retains_state_without_duplicate(desk,providers,monkeypatch):
    body=callbacks.Appointment(slot=future(),appliance="TV",issue="display",language="Hindi",requestId="retry")
    ambiguous=AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(callbacks,"notify",ambiguous)
    for _ in range(2):
        with pytest.raises(HTTPException):
            await callbacks.schedule(desk.store,"customer",body)
    assert ambiguous.await_count==1 and providers=={"calendar":1,"task":1}


async def test_invite_contains_real_calendar_attachment_and_approved_copies(desk,monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL","https://desk.example.invalid")
    monkeypatch.setenv("ZENDESK_SUBDOMAIN","desk-test")
    delivered=[]
    async def mail(gateway,message):
        delivered.append(BytesParser(policy=policy.default).parsebytes(message.as_bytes()))
        return {"messageId":"provider-id"}
    monkeypatch.setattr(field_mail,"send_message",mail)
    row={"id":"a"*32,"slot":future(),"generation":2,"email":"guest@example.invalid","customerName":"Anya",
         "phone":"+12025550123","appliance":"Fridge","issue":"noise","language":"TELUGU"}
    await callbacks.notify(row,False)
    await callbacks.notify(row,True)
    first,second=delivered
    assert first["To"]=="guest@example.invalid" and "support@desk-test.zendesk.com" in str(first["Cc"])
    assert next(first.iter_attachments()).get_payload(decode=True).startswith(b"BEGIN:VCALENDAR")
    first_html = first.get_body(preferencelist=("html",)).get_content()
    ready_html = second.get_body(preferencelist=("html",)).get_content()
    assert "Answer Call Now" in ready_html and "&amp;answer=1" in ready_html
    assert "answer=1" not in first_html and b"answer=1" not in next(first.iter_attachments()).get_payload(decode=True)
    assert b"answer=1" in next(second.iter_attachments()).get_payload(decode=True)
    assert b"SEQUENCE:2" in next(first.iter_attachments()).get_payload(decode=True)
    assert b"SEQUENCE:3" in next(second.iter_attachments()).get_payload(decode=True)
    assert first["Message-ID"]!=second["Message-ID"]


async def seed_job(desk):
    session=await desk.create(customer_profile=profile())
    sid=session["id"]; ref=public_ref(sid)
    ticket={"ticketId":"VKT-A","sessionId":sid,"customerUid":"customer","issue":"fan stops"}
    desk.store.resources["tickets","VKT-A"]=ticket
    await desk.store.record_booking({**ticket,"reference":ref,"slot":future(),"appliance":"AC","status":"scheduled",
                                    "latestUpdate":"Booked","updatedAt":future()})
    desk.store.resources[STAFF,email_key("tech@example.invalid")]={"role":"technician","email":"tech@example.invalid"}
    return ref


async def test_job_otp_and_provider_finalization_retries(desk,monkeypatch):
    ref=await seed_job(desk)
    progress_mail = AsyncMock(return_value={"messageId":"progress-receipt"})
    monkeypatch.setattr(field_mail, "send", progress_mail)
    staff="tech@example.invalid"
    with pytest.raises(HTTPException):
        await field_jobs.assign(desk.store,ref,"not-staff@example.invalid")
    specialist=await field_jobs.assign(desk.store,ref,staff)
    assert specialist["status"]=="Assigned" and specialist["phone"]==profile()["phone"] and "completionOtp" not in specialist
    row=desk.store.resources["bookings",ref]
    code=field_jobs.view(row,True)["completionOtp"]
    with pytest.raises(HTTPException):
        await field_jobs.progress(desk,ref,"other@example.invalid",field_jobs.Progress(status="En Route"))
    with pytest.raises(HTTPException):
        await field_jobs.progress(desk,ref,staff,field_jobs.Progress(status="Arrived"))
    for step in ("En Route","Arrived","Diagnosing"):
        await field_jobs.progress(desk,ref,staff,field_jobs.Progress(status=step))
    with pytest.raises(HTTPException):
        await field_jobs.progress(desk,ref,staff,field_jobs.Progress(status="Resolved",otp="0000" if code!="0000" else "1111",partsCost=2,serviceCost=0))
    assert desk.store.resources["bookings",ref]["_otpFailures"]==1
    assert progress_mail.await_count == 4  # assignment and three status emails
    effects=[AsyncMock(return_value={"id":"receipt","messageId":"invoice-accepted"}) for _ in range(4)]
    monkeypatch.setattr(field_jobs,"close_zendesk",effects[0]);monkeypatch.setattr(field_jobs,"ledger",effects[1])
    monkeypatch.setattr(LiveTools,"generate_slides",effects[2]);monkeypatch.setattr(field_mail,"send",effects[3])
    monkeypatch.setenv("GOOGLE_SHEET_ID","sheet");monkeypatch.setenv("GOOGLE_SLIDES_ID","slides")
    monkeypatch.setenv("GOOGLE_PROOF_FOLDER_ID","folder")
    body=field_jobs.Progress(status="Resolved",otp=code,partsCost=2,serviceCost=0)
    for _ in range(2):
        final=await field_jobs.progress(desk,ref,staff,body)
        assert final["receiptStatus"]=="sent" and final["status"]=="Resolved" and "completionOtp" not in final
    assert [f.await_count for f in effects]==[1,1,1,1] and desk.store.resources["tickets","VKT-A"]["state"]=="resolved"
    assert not any(code==v for v in desk.store.resources["bookings",ref].values())
    assert effects[3].await_args.args[0]==profile()["email"]


async def test_trial_expiry_does_not_block_field_closure(monkeypatch):
    monkeypatch.setattr(field_jobs,"enabled",lambda:True)
    monkeypatch.setattr(field_jobs,"Zendesk",lambda _:type("Client",(),{"lookup":AsyncMock(side_effect=ZendeskAccessUnavailable("expired"))})())
    assert (await field_jobs.close_zendesk({"zendeskTicketId":"55"},"guest@example.invalid"))["provider"]=="FIRESTORE NATIVE"


async def test_qa_cleanup_scope_and_technician_role(desk,monkeypatch):
    monkeypatch.setenv("VYLKOR_SUPERVISOR_ACCOUNT",profile()["email"])
    assert await role_for(desk.store,profile()["email"])=="admin"
    assert not can_handle({"role":"technician"},{"reason":"HIGH_VALUE_REFUND"})
    assert can_handle({"role":"technician"},{"reason":"TECHNICAL_SPECIALIST"})
    ref=await seed_job(desk)
    desk.store.resources["bookings",ref]["slot"]="2099-12-06T10:00:00+05:30"
    desk.store.resources["tickets","VKT-A"]["slot"]="6 Dec 2099"
    desk.store.resources["users","customer"]["address"]["line1"]="QA-01 Test address"
    desk.store.resources["bookings","other"]={"reference":"other","slot":"2099-12-06","customerUid":"other"}
    assert len(await field_ops.qa_records(desk.store,"customer"))==3
    assert await field_ops.cleanup(desk.store,"customer")==3
    assert (await field_ops.qa_records(desk.store,"customer"))==[] and not await desk.store.read_customer_records("customer")
    assert "_qaArchived" not in desk.store.resources["bookings","other"]
    assert any(r.get("address",{}).get("line1")=="QA-01 Test address" for (kind,_),r in desk.store.resources.items() if kind=="vylkor_admin")


def test_signed_task_and_admin_access(desk,monkeypatch):
    app=FastAPI(); app.include_router(field_ops.ops_router(desk))
    user={"role":"customer","uid":"customer","email":"customer@example.invalid"}
    async def who(*args):
        return user
    monkeypatch.setattr(field_ops,"identity_from_connection",who)
    with TestClient(app) as client:
        assert client.post("/internal/scheduled-callbacks/"+"c"*32+"/1").status_code==403
        for path in ("/api/admin/settings","/api/technician/jobs","/api/admin/jobs","/api/admin/qa"):
            assert client.get(path).status_code==403
        user["role"]="supervisor"
        assert client.get("/api/admin/settings").status_code==200
        assert client.put("/api/admin/staff",json={"email":"tech@example.invalid","role":"admin"}).status_code==403
        user["role"]="admin"
        saved=client.put("/api/admin/settings",json={"refundThreshold":8000,"workingStart":"08:00","workingEnd":"16:00"})
        assert saved.status_code==200 and saved.json()["refundThreshold"]==8000
        sid=asyncio.run(desk.create(customer_profile=profile()))["id"]
        assert asyncio.run(desk.store.get(sid))["_refundThreshold"]==8000
        assert not evaluate(["refund 8000"],8000) and evaluate(["refund 8001"],8000)


async def test_google_tasks_uses_exact_time_and_generation_scoped_credential(monkeypatch):
    import json
    import httpx
    from starlette.requests import Request
    from backend.customer_auth import opened
    for key,value in {"PUBLIC_BASE_URL":"https://owned.example.invalid","GOOGLE_CLOUD_PROJECT":"example-project",
        "GOOGLE_CLOUD_LOCATION":"us-central1","VYLKOR_FCR_TASK_QUEUE":"receipts"}.items():
        monkeypatch.setenv(key,value)
    monkeypatch.delenv("VYLKOR_CALLBACK_TASK_IDENTITY",raising=False)
    monkeypatch.setattr(callbacks,"adc_token",lambda:"authorized-test")
    seen={}
    def provider(request):
        assert request.headers["authorization"]=="Bearer authorized-test"
        seen.update(json.loads(request.content)["task"])
        return httpx.Response(200,json={"name":seen["name"]})
    client=httpx.AsyncClient(transport=httpx.MockTransport(provider))
    monkeypatch.setattr(callbacks.httpx,"AsyncClient",lambda **kw:client)
    row={"id":"a"*32,"slot":future(),"generation":2}
    await callbacks.enqueue(row)
    assert datetime.fromisoformat(seen["scheduleTime"])==datetime.fromisoformat(row["slot"])
    req=seen["httpRequest"]
    assert req["url"].endswith("/internal/scheduled-callbacks/"+row["id"]+"/2")
    token=req["headers"]["X-Vylkor-Callback"]
    assert opened(callbacks.PURPOSE,token)==callbacks.generation_id(row)
    task=Request({"type":"http","headers":[(b"x-vylkor-callback",token.encode())]})
    await callbacks.authorize_task(task,row["id"],2)
    with pytest.raises(HTTPException):
        await callbacks.authorize_task(task,row["id"],3)


async def test_calendar_event_attendee_verifies_and_conflict_adopts_same_generation(monkeypatch):
    from vylkor_mcp.http import ProviderHTTPError
    monkeypatch.setenv("GOOGLE_CALENDAR_ID","owned@example.invalid")
    row={"id":"a"*32,"slot":future(),"generation":2,"email":"caller@example.invalid"}
    sent={}
    async def workspace(self,method,url,**opts):
        if method=="POST":
            sent.update(opts["body"])
            assert opts["params"]["sendUpdates"]=="none"
            raise ProviderHTTPError(409)
        return {**sent,"htmlLink":"https://calendar.google.com/calendar/event?eid=example"}
    monkeypatch.setattr(callbacks.Gateway,"workspace",workspace)
    ack=await callbacks.calendar(row)
    assert ack["eventId"]==callbacks.generation_id(row)
    assert sent["visibility"]=="private" and sent["attendees"]==[{"email":row["email"]}]
    assert sent["transparency"]=="transparent"


@pytest.mark.parametrize("wrong_attendee", [False, True])
async def test_complete_calendar_insert_receipt_checks_ownership_without_another_round_trip(monkeypatch, wrong_attendee):
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "owned@example.invalid")
    row = {"id":"c"*32, "slot":future(), "generation":1, "email":"caller@example.invalid"}
    async def insert(_gateway, method, _url, **opts):
        assert method == "POST"
        event = {**opts["body"], "htmlLink":"https://calendar.google.com/calendar/event?eid=example"}
        if wrong_attendee:
            event["attendees"] = [{"email":"other@example.invalid"}]
        return event
    monkeypatch.setattr(callbacks.Gateway, "workspace", insert)
    if wrong_attendee:
        with pytest.raises(ValueError, match="could not confirm"):
            await callbacks.calendar(row)
    else:
        assert (await callbacks.calendar(row))["eventId"] == callbacks.generation_id(row)


async def test_field_ledger_changes_only_owned_public_status_cell(desk,monkeypatch):
    ref=await seed_job(desk)
    record=desk.store.resources["bookings",ref]
    context=await desk.store.get(record["sessionId"])
    context["actions"]=[{"tool":"append_ledger","success":True,"payload":{"result":{
        "updatedRange":"Service!A8:D8","spreadsheetId":"sheet","url":"https://sheets.example.invalid/visit"}}}]
    monkeypatch.setenv("GOOGLE_SHEET_ID","sheet")
    table={"Service!A8":ref, "Service!D8":"BOOKED"}
    writes=[]
    async def workspace(self,method,url,**opts):
        from urllib.parse import unquote
        cell=unquote(url.rsplit("/",1)[1])
        if method=="PUT":
            writes.append(cell)
            table[cell]=opts["body"]["values"][0][0]
        return {"values":[[table[cell]]]}
    monkeypatch.setattr(field_jobs.Gateway,"workspace",workspace)
    assert (await field_jobs.ledger(record,context))["updatedRange"]=="Service!D8"
    assert table["Service!D8"]=="RESOLVED" and writes==["Service!D8"]
    table["Service!A8"]="VD-OTHER"
    with pytest.raises(field_jobs.ToolError):
        await field_jobs.ledger(record,context)
    assert writes==["Service!D8"]


async def test_operator_completion_gets_final_receipt_after_preliminary_confirmation(desk,monkeypatch):
    monkeypatch.setenv("GOOGLE_SHEET_ID","sheet");monkeypatch.setenv("GOOGLE_SLIDES_ID","slides")
    monkeypatch.setenv("GOOGLE_PROOF_FOLDER_ID","folder")
    session=await desk.create(customer_profile=profile())
    sid=session["id"]
    case={"reference":"ESC-EVIDENCE","reason":"TECHNICAL_SPECIALIST","route":"Technical Specialist Live Transfer",
          "status":"resolved","dispatches":[{"success":True,"name":"document","proofUrl":"https://docs.example.invalid/summary"}],
          "severity":"high"}
    doc=await desk.store.update(sid,lambda d:d.update(status="resolved",escalation=case,
                finalConfirmation={"status":"accepted","messageId":"preliminary"}))
    mail=AsyncMock(return_value={"messageId":"operator-final"})
    monkeypatch.setattr(field_mail,"send",mail)
    for _ in range(2):
        await field_jobs.handoff_confirmation(desk,doc)
    assert (await desk.store.get(sid))["finalConfirmation"]["messageId"]=="operator-final"
    assert mail.await_count==1 and mail.await_args.args[0]=="customer@example.invalid"
    assert ("Service summary","https://docs.example.invalid/summary") in mail.await_args.args[5]


async def test_voice_callback_uses_original_spoken_time_replays_once_and_moves_same_appointment(desk, providers):
    sid = (await desk.create(customer_profile=profile()))["id"]
    await desk.input_text(sid, "My refrigerator is running but it is not cooling.", "symptom")
    request = "Can you call me right after two minutes?"
    await desk.input_text(sid, request, "request")
    result = await callbacks.execute_voice_callback(desk, sid, {"slot":"2003-12-12T11:52:00+05:30"}, request, "request", "en")
    state = await desk.store.get(sid)
    anchor = datetime.fromisoformat(state["transcript"][-1]["time"]).replace(microsecond=0)
    assert (datetime.fromisoformat(result["slot"])-anchor) == timedelta(minutes=2)
    assert result["emailSent"] and result["delivery"] == "in-app ring and email"
    assert result["issue"].startswith("My refrigerator")
    assert (await callbacks.execute_voice_callback(desk, sid, {}, request, "request", "en"))["id"] == result["id"]
    await desk.input_text(sid, "Please call me after two minutes.", "repeat")
    assert (await callbacks.execute_voice_callback(desk, sid, {}, "Please call me after two minutes.", "repeat", "en"))["slot"] == result["slot"]
    assert providers == {"calendar":1,"task":1,"invite":1}
    later = (anchor.astimezone(callbacks.IST) + timedelta(minutes=10)).strftime("%I:%M %p")
    change = "Schedule at " + later + " instead."
    await desk.input_text(sid, change, "correction")
    moved = await callbacks.execute_voice_callback(desk, sid, {}, change, "correction", "en")
    assert moved["id"] == result["id"] and moved["slot"] != result["slot"]
    assert providers == {"calendar":2, "cancel":1, "task":2, "invite":2}
    await desk.input_text(sid, "Don't call me after two minutes.", "decline")
    with pytest.raises(HTTPException, match="request from the customer"):
        await callbacks.execute_voice_callback(desk, sid, {"slot":future()}, "Don't call me after two minutes.", "decline", "en")


async def test_cached_voice_turn_cannot_authorize_callback_after_a_new_customer_turn(desk, providers):
    sid = (await desk.create(customer_profile=profile()))["id"]
    words = "Please call me back in two minutes."
    stale = await desk.input_text(sid, words, "original")
    await desk.input_text(sid, "Never mind. Do not schedule a callback.", "changed")
    with pytest.raises(HTTPException, match="authorized customer turn changed"):
        await callbacks.execute_voice_callback(desk, sid, {}, words, "original", "en", recorded=stale)
    assert not providers


async def test_open_priority_case_allows_explicit_callback_until_customer_goodbye(desk, providers):
    sid = (await desk.create(customer_profile=profile()))["id"]
    words = "Please call me after two minutes."
    await desk.input_text(sid, words, "verified-callback")
    await desk.store.update(sid, lambda d: d.update(status="escalated", escalation={"contactMode":"priority_follow_up"}))
    result = await callbacks.execute_voice_callback(desk, sid, {}, words, "verified-callback", "en")
    assert result["emailSent"] and providers["calendar"] == 1
    await desk.store.update(sid, lambda d: d.update(_customerWorkflowEnded=True))
    with pytest.raises(HTTPException, match="verified active"):
        await callbacks.execute_voice_callback(desk, sid, {}, words, "verified-callback", "en")
    assert providers["calendar"] == 1


def test_callback_clocks_use_the_real_india_turn_including_midnight():
    from backend.text_intent import requested_callback_slot
    instant = datetime.fromisoformat("2026-12-12T23:49:04+05:30")
    assert requested_callback_slot("Schedule at 11:52.", instant).isoformat() == "2026-12-12T23:52:00+05:30"
    late = instant.replace(minute=59)
    for words in ("call me right after two minutes", "दो मिनट बाद मुझे कॉल करें", "రెండు నిమిషాల తర్వాత నాకు కాల్ చేయండి"):
        assert requested_callback_slot(words, late).isoformat() == "2026-12-13T00:01:04+05:30"


async def test_phone_records_and_schedules_first_request_with_verified_gmail(desk, providers, monkeypatch):
    from backend.phone import PhoneCall
    from backend.field_data import doc_read
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "production-queue")
    queued = []
    async def enqueue(row, *, confirmation=False):
        queued.append((row["id"], row["generation"], confirmation))
        return {"task":"mail" if confirmation else "ring"}
    monkeypatch.setattr(callbacks, "enqueue", enqueue)
    call = PhoneCall(desk, "verified-test-session", "+12025550123", "1")
    await call.start()
    await desk.store.update(call.sid, lambda d: d.update(customerUid="customer", customerProfile=profile()))
    await call.caller_turn("The refrigerator is running but not cooling.", "")
    call.turn = "2"
    result = await call.caller_turn("Can you call me right after two minutes?", "")
    receipt = result["callbackReceipt"]
    assert receipt["status"] == "scheduled" and receipt["emailStatus"] == "accepted" and receipt["emailSent"]
    assert queued == [(receipt["id"], 1, False), (receipt["id"], 1, True)] and providers == {"calendar":1, "invite":1}
    await callbacks.confirm_email(desk.store, receipt["id"], 1)
    await callbacks.confirm_email(desk.store, receipt["id"], 1)
    assert providers == {"calendar":1, "invite":1}
    assert (await doc_read(desk.store, CALLBACKS, receipt["id"]))["_effects"]["confirmation-1"]["state"] == "done"
    repeated = await call.schedule_callback("bad model time", "", "", "ENGLISH")
    assert repeated["id"] == receipt["id"] and repeated["emailSent"]


def test_spoken_absolute_restatement_uses_explicit_pm_and_india_date():
    from backend.text_intent import requested_callback_slot
    at = datetime.fromisoformat("2026-12-13T00:32:00+05:30")
    for words in ("Now. Please change my callback to 11:52 at night. 11:52 PM tonight.",
                  "Yes, schedule at 11:52 tonight.", "11:52 PM. I said 11:52."):
        assert requested_callback_slot(words, at).isoformat() == "2026-12-13T23:52:00+05:30"
    assert requested_callback_slot("11:52 in the morning.", at).isoformat() == "2026-12-13T11:52:00+05:30"
    assert requested_callback_slot("11:52 AM or 11:52 PM?", at) is None


async def test_named_provision_retries_only_missing_idempotent_provider_receipts(desk, providers, monkeypatch):
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "live-queue")
    attempted = Counter()
    async def queue(row, *, confirmation=False):
        kind = "mail" if confirmation else "ring"
        attempted[kind] += 1
        if confirmation and attempted[kind] == 1:
            raise ValueError("temporary delivery failure")
        return {"task":kind}
    monkeypatch.setattr(callbacks, "enqueue", queue)
    body = callbacks.Appointment(slot=future(), appliance="fridge", issue="Door alarm", language="ENGLISH", requestId="retry")
    with pytest.raises(HTTPException, match="still pending"):
        await callbacks.schedule(desk.store, "customer", body, defer_notice=True)
    row = desk.store.resources[CALLBACKS, callbacks.fingerprint("customer/retry")[:32]]
    assert row.get("calendarUrl") and not row["_effects"].get("mail-task-1")
    with pytest.raises(HTTPException, match="still being verified"):
        await callbacks.confirm_email(desk.store, row["id"], 1)
    result = await callbacks.schedule(desk.store, "customer", body, defer_notice=True)
    assert result["emailStatus"] == "pending" and attempted == {"mail":2, "ring":1} and providers == {"calendar":1}
    await callbacks.confirm_email(desk.store, result["id"], 1)
    assert providers == {"calendar":1, "invite":1}


async def test_generation_change_between_worker_read_and_mail_claim_suppresses_stale_gmail(desk, providers, monkeypatch):
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "production-queue")
    monkeypatch.setattr(callbacks, "enqueue", AsyncMock(return_value={"task":"named"}))
    body = callbacks.Appointment(slot=future(), appliance="fridge", issue="noise", language="ENGLISH", requestId="late-mail")
    first = await callbacks.schedule(desk.store, "customer", body, defer_notice=True)
    entered, resume = asyncio.Event(), asyncio.Event()
    original = callbacks.effect
    async def pause_at_claim(store, collection, key, name, execute, **kwargs):
        if name == "confirmation-1":
            entered.set()
            await resume.wait()
        return await original(store, collection, key, name, execute, **kwargs)
    monkeypatch.setattr(callbacks, "effect", pause_at_claim)
    worker = asyncio.create_task(callbacks.confirm_email(desk.store, first["id"], 1))
    await asyncio.wait_for(entered.wait(), 2)
    moved = await callbacks.reschedule(desk.store, "customer", first["id"], future(2), defer_notice=True)
    assert first["slot"] != moved["slot"]
    resume.set()
    assert await worker == {"status":"superseded"} and providers["invite"] == 0
    await callbacks.confirm_email(desk.store, first["id"], 2)
    await callbacks.confirm_email(desk.store, first["id"], 2)
    assert providers["invite"] == 1


async def test_manual_reschedule_requires_calendar_and_both_named_task_receipts(desk, providers, monkeypatch):
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "production-queue")
    monkeypatch.setattr(callbacks, "enqueue", AsyncMock(return_value={"task":"named"}))
    monkeypatch.setattr(callbacks, "calendar", AsyncMock(side_effect=ValueError("provider unavailable")))
    body = callbacks.Appointment(slot=future(), appliance="fridge", issue="noise", language="ENGLISH", requestId="partial-cal")
    with pytest.raises(HTTPException, match="still pending"):
        await callbacks.schedule(desk.store, "customer", body, defer_notice=True)
    i = callbacks.fingerprint("customer/partial-cal")[:32]
    with pytest.raises(HTTPException) as paused:
        await callbacks.reschedule(desk.store, "customer", i, future(2), defer_notice=True)
    assert paused.value.status_code == 409 and desk.store.resources[CALLBACKS, i]["generation"] == 1


async def test_inflight_and_ambiguous_gmail_receipts_survive_correction_without_redelivery(desk, providers, monkeypatch):
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "production-queue")
    monkeypatch.setattr(callbacks, "enqueue", AsyncMock(return_value={"task":"named"}))
    body = callbacks.Appointment(slot=future(), appliance="fridge", issue="noise", language="ENGLISH", requestId="ambiguous-mail")
    i = (await callbacks.schedule(desk.store, "customer", body, defer_notice=True))["id"]
    entered, resume = asyncio.Event(), asyncio.Event()
    async def delayed(row, ready):
        entered.set()
        await resume.wait()
        raise TimeoutError("Gmail response lost after submission")
    send = AsyncMock(side_effect=delayed)
    monkeypatch.setattr(callbacks, "notify", send)
    old = asyncio.create_task(callbacks.confirm_email(desk.store, i, 1))
    await asyncio.wait_for(entered.wait(), 2)
    with pytest.raises(HTTPException, match="currently being sent"):
        await callbacks.reschedule(desk.store, "customer", i, future(2), defer_notice=True)
    resume.set()
    with pytest.raises(HTTPException):
        await old
    with pytest.raises(HTTPException):
        await callbacks.confirm_email(desk.store, i, 1)
    assert desk.store.resources[CALLBACKS, i]["_effects"]["confirmation-1"]["state"] == "review"
    await callbacks.reschedule(desk.store, "customer", i, future(2), defer_notice=True)
    assert await callbacks.confirm_email(desk.store, i, 1) == {"status":"superseded"}
    send.assert_awaited_once()
