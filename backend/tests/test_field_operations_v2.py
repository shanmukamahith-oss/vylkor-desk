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
    effects=[AsyncMock(return_value={"id":"receipt"}) for _ in range(4)]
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
