"""Customer-bound Zendesk Support v2 contracts with instrumented HTTP and actual Desk entry points."""
import asyncio
from collections import Counter
from copy import deepcopy
import json
import base64
from email import message_from_bytes, policy

import httpx
import pytest

from backend import service
from backend.field_data import CONFIG
from backend.service import Desk
from backend.storage import MemoryStore
from vylkor_mcp import ToolError, ToolHub
from vylkor_mcp.http import Gateway
from vylkor_mcp.mail import send_booking_mail, send_complaint_mail, send_customer_escalation
from vylkor_mcp import zendesk
from vylkor_mcp.zendesk import GROUP_SCOPE, TICKET_SCOPE, TOKEN_SECONDS, Zendesk

PROFILE = {"uid": "zd-owner", "name": "Test Customer", "phone": "+12025550175", "email": "caller@example.invalid",
           "address": {"line1": "7 Test Road", "city": "Chennai", "state": "TN", "pincode": "600001"},
           "location": {"lat": 13.1, "lng": 80.2}}
SLOT = "2099-02-11T10:00:00+05:30"
GROUP = "Billing & Refund Supervisor"


class Store(MemoryStore):
    name = "firestore"


@pytest.fixture
def desk(monkeypatch):
    for k, v in {
        "VYLKOR_CONNECTORS": "live", "ZENDESK_SUBDOMAIN": "scoped-vylkor",
        "ZENDESK_OAUTH_CLIENT_ID": "fixture-client", "ZENDESK_OAUTH_CLIENT_SECRET": "fixture-secret",
        "GOOGLE_SHEET_ID": "ledger", "GOOGLE_PROOF_FOLDER_ID": "proof", "GOOGLE_SLIDES_ID": "weekly",
        "PUBLIC_BASE_URL": "https://service.example.invalid", "GOOGLE_DISPATCH_TO": "field@example.invalid",
    }.items():
        monkeypatch.setenv(k, v)
    store = Store()
    store.resources["users", PROFILE["uid"]] = deepcopy(PROFILE)
    return Desk(store)


class Tenant:
    def __init__(self):
        self.ticket = {}
        self.requests = Counter()
        self.grants = Counter()
        self.requester = PROFILE["email"]
        self.group_exists = True
        self.group = GROUP
        self.group_id = 77
        self.fail_create_after_commit = False
        self.stale_update = False

    def respond(self, request):
        path = request.url.path.removeprefix("/api/v2/")
        self.requests[request.method, path] += 1
        assert request.url.host == "scoped-vylkor.zendesk.com"
        if path == "/oauth/tokens":
            assert request.method == "POST" and "Authorization" not in request.headers
            assert request.headers["Content-Type"] == "application/json"
            body = json.loads(request.content)
            scope = body["scope"]
            assert scope in {TICKET_SCOPE, GROUP_SCOPE}
            assert body == {"grant_type": "client_credentials", "client_id": "fixture-client",
                            "client_secret": "fixture-secret", "scope": scope, "expires_in": 86400}
            self.grants[scope] += 1
            kind = "groups" if scope == GROUP_SCOPE else "tickets"
            return httpx.Response(200, json={"access_token": f"{kind}-{self.grants[scope]}",
                                              "token_type": "bearer", "expires_in": 86400})
        scope = GROUP_SCOPE if path == "groups/autocomplete.json" else TICKET_SCOPE
        kind = "groups" if scope == GROUP_SCOPE else "tickets"
        assert request.headers["Authorization"] == f"Bearer {kind}-{self.grants[scope]}"
        if path == "users/me.json":
            result = {"user": {"id": 11, "role": "agent", "active": True}}
        elif path == "tickets/count.json":
            result = {"count": {"value": 9}}
        elif path == "users/12.json":
            result = {"user": {"id": 12, "email": self.requester}}
        elif path == "groups/autocomplete.json":
            assert request.url.params["name"] == self.group
            result = {"groups": [{"id": self.group_id, "name": self.group}] if self.group_exists else []}
        elif path == "tickets.json" and request.method == "GET":
            assert request.url.params["external_id"] == self.ticket["external_id"]
            result = {"tickets":[self.ticket]}
        elif path == "tickets.json" and request.method == "POST":
            assert request.headers["Idempotency-Key"]
            self.ticket = {**json.loads(request.content)["ticket"], "id": 381, "status": "open", "requester_id": 12,
                           "encoded_id": "FIXTURE-381",
                           "updated_at": "2098-12-02T06:00:00Z"}
            if self.fail_create_after_commit:
                raise httpx.ReadTimeout("controlled response loss")
            result = {"ticket": self.ticket}
        elif path == "tickets/381.json":
            if request.method == "PUT":
                body = json.loads(request.content)["ticket"]
                assert body["safe_update"] and body["updated_stamp"] == self.ticket["updated_at"]
                if self.stale_update:
                    self.stale_update = False
                    self.ticket["tags"].append("agent-reviewed")
                    self.ticket["updated_at"] = "2098-12-02T06:00:01Z"
                    return httpx.Response(409)
                self.ticket.update(body)
            result = {"ticket": self.ticket}
        else:
            raise AssertionError(path)
        return httpx.Response(200, json=result)


@pytest.fixture
def tenant(monkeypatch):
    tenant = Tenant()
    transport = httpx.MockTransport(tenant.respond)
    original = httpx.AsyncClient
    monkeypatch.setattr(service.httpx, "AsyncClient", lambda **kwargs: original(transport=transport, **kwargs))
    return tenant


async def book(desk, monkeypatch):
    mails = {}
    async def capture(self, method, url, *, body=None, params=None):
        assert method == "POST" and url == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
        msg = message_from_bytes(base64.urlsafe_b64decode(body["raw"]), policy=policy.default)
        name = "send_dispatch" if str(msg["Subject"]).startswith("[VYLKOR DISPATCH]") else "send_receipt"
        assert name not in mails
        mails[name] = msg
        return {"id": "msg-" + name}
    monkeypatch.setattr(Gateway, "workspace", capture)
    async def workspace(self, name, args, sid):
        if name == "book_dispatch":
            return {"eventId": "event", "ticketId": args["ticketId"], "slot": args["slot"],
                    "htmlLink": "https://calendar.google.com/calendar/event?eid=slot"}
        if name == "publish_visit_reference":
            return {"eventId": "ref-event", "url": "https://calendar.google.com/calendar/event?eid=public"}
        if name == "append_ledger":
            return {"updatedRange": "Service!A3:D3", "url": "https://docs.google.com/spreadsheets/d/ledger/edit"}
        if name == "generate_slides":
            return {"presentationId": "weekly", "url": "https://docs.google.com/presentation/d/weekly/edit"}
        if name == "create_service_document":
            return {"documentId": "summary", "url": "https://docs.google.com/document/d/summary/edit",
                    "policySource": {"url": "https://docs.google.com/document/d/sop/edit"}}
        assert name in {"send_receipt", "send_dispatch"}
        async with httpx.AsyncClient() as client:
            return await send_booking_mail(Gateway(client), sid, args, self.context, specialist=name == "send_dispatch")
    monkeypatch.setattr(ToolHub, "execute", workspace)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.message(sid, "My TV has no display.")
    await desk.message(sid, "The power light is on. I can hear sound.")
    await desk.message(sid, "I still cannot see the menu. Book a specialist visit for 2099-02-11 at 10 AM.")
    state = await desk.message(sid, "Yes, please book it.")
    receipt = next(a["payload"]["result"] for a in state["actions"] if a["tool"] == "book_service_visit")
    return sid, receipt, mails


async def test_booking_owned_dual_lookup_and_links_in_both_delivered_templates(desk, tenant, monkeypatch):
    sid, receipt, mails = await book(desk, monkeypatch)
    assert receipt["success"] and receipt["zendeskTicketId"] == "381"
    t = tenant.ticket
    assert t["external_id"] == receipt["ticketId"] and t["requester"]["email"] == PROFILE["email"]
    assert t["comment"]["public"] is False
    for value in ("7 Test Road", PROFILE["phone"], "google.com/maps/", "docs.google.com/document/",
                  "docs.google.com/spreadsheets/", "2099 at 10:00 AM IST", "TV has no display"):
        assert value in t["comment"]["body"]
    for key, msg in mails.items():
        assert msg["From"].addresses[0].addr_spec == "shanmukamahith@gmail.com"
        copies = [a.addr_spec for a in msg["Cc"].addresses]
        if key == "send_receipt":
            assert msg["To"].addresses[0].addr_spec == PROFILE["email"]
            assert copies == ["shanmukamahith@gmail.com", "support@scoped-vylkor.zendesk.com"]
            assert msg["Reply-To"].addresses[0].addr_spec == "shanmukamahith@gmail.com"
            assert 'href="mailto:support+idFIXTURE-381@scoped-vylkor.zendesk.com"' in msg.get_body(preferencelist=("html",)).get_content()
            assert msg["X-Vylkor-Zendesk-Ticket"] == "ZD-381" and "[#ZD-381] (Request #381)" in msg["Subject"]
            assert all("[FIXTURE-381]" in msg.get_body(preferencelist=(mime,)).get_content() for mime in ("plain", "html"))
        else:
            assert msg["To"].addresses[0].addr_spec == "field@example.invalid" and copies == ["shanmukamahith@gmail.com"]
        assert [a.get_content_type() for a in msg.iter_attachments()] == ["text/calendar", "text/plain"]
        text = msg.get_body(preferencelist=("plain",)).get_content()
        expected = "/agent/tickets/" if key == "send_dispatch" else "/hc/requests/"
        assert f"https://scoped-vylkor.zendesk.com{expected}381" in text and "#ZD-381" in text and receipt["ticketId"] in text
    tenant.ticket["status"] = "pending"
    answer = await desk.invoke(sid, "get_ticket_status", {"ticket_id": "#ZD-381"})
    assert answer["zendeskVerified"] and answer["zendeskStatus"] == "pending" and "pending" in answer["confirmation"]
    other = (await desk.create(customer_profile={**PROFILE, "uid": "different", "email": "other@example.invalid"}))["id"]
    before = tenant.requests.copy()
    assert not (await desk.invoke(other, "get_ticket_status", {"ticket_id": "#ZD-381"}))["found"]
    assert tenant.requests == before
    tenant.requester = "reassigned@example.invalid"
    stale = await desk.invoke(sid, "get_ticket_status", {"ticket_id": receipt["ticketId"]})
    assert stale["zendeskVerified"] is False and "zendeskStatus" not in stale
    assert tenant.requests["POST", "tickets.json"] == 1


@pytest.mark.parametrize(("group_exists", "threshold"), [(True, 5000), (False, 5000), (True, 2500)])
async def test_urgent_supervisor_ticket_and_queue_require_readback(desk, tenant, monkeypatch, group_exists, threshold):
    await desk.store.resource(CONFIG, "settings", lambda row: row.update(refundThreshold=threshold))
    tenant.group_exists = group_exists
    original = Desk._notify
    async def notify(self, channel, doc):
        if channel == "zendesk":
            return await original(self, channel, doc)
        return {"externalId": channel + "-verified"}
    monkeypatch.setattr(Desk, "_notify", notify)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.input_text(sid, f"I request a refund of Rs. {threshold}")
    assert tenant.requests["POST", "tickets.json"] == 0
    call = await desk.input_text(sid, f"My refund amount is Rs. {threshold + 1}")
    route = call["escalation"]
    assert route["route"] == GROUP and route["alertAccepted"]
    zd = next(d for d in route["dispatches"] if d["name"] == "zendesk")
    assert zd["success"] is group_exists and zd["externalId"] == "ZD-381"
    assert zd["proofUrl"] == "https://scoped-vylkor.zendesk.com/agent/tickets/381"
    assert tenant.grants == {TICKET_SCOPE: 1, GROUP_SCOPE: 1}
    assert tenant.ticket["priority"] == "urgent" and {f"refund-over-{threshold}", "billing-refund-supervisor"} <= set(tenant.ticket["tags"])
    assert (route["routingStatus"] == "verified") is group_exists
    await desk.escalate(sid)
    assert tenant.requests["POST", "tickets.json"] == 1
    if group_exists:
        tenant.group, tenant.group_id = "Safety & Field Emergency Supervisor", 82
        await desk.input_text(sid, "The unit is giving an electric shock")
        assert tenant.requests["POST", "tickets.json"] == 1 and tenant.requests["PUT", "tickets/381.json"] == 1
        assert tenant.ticket["group_id"] == 82 and "safety-hazard" in tenant.ticket["tags"]


async def test_submitted_booking_with_lost_zendesk_response_is_not_recreated(desk, tenant, monkeypatch):
    tenant.fail_create_after_commit = True
    sid, receipt, mails = await book(desk, monkeypatch)
    assert receipt["bookingVerified"] and receipt["success"] and receipt["zendeskTicketId"] == "381"
    assert set(mails) == {"send_dispatch", "send_receipt"}
    assert mails["send_receipt"]["X-Vylkor-Zendesk-Ticket"] == "ZD-381"
    assert tenant.requests["GET", "tickets.json"] == 1
    await desk.invoke(sid, "book_service_visit", {"appliance": "television", "slot": SLOT})
    assert tenant.requests["POST", "tickets.json"] == 1


async def test_complaint_booking_and_handoff_use_one_verified_ticket_and_customer_thread(desk, tenant, monkeypatch):
    delivered = []

    async def capture(self, method, url, *, body=None, params=None):
        assert method == "POST" and url.endswith("/gmail/v1/users/me/messages/send")
        delivered.append(message_from_bytes(base64.urlsafe_b64decode(body["raw"]), policy=policy.default))
        return {"id": f"accepted-{len(delivered)}"}

    monkeypatch.setattr(Gateway, "workspace", capture)
    sid, tid = "test-conversation", "VKT-TEST-1234"
    details = {"appliance": "air conditioner", "issue": "Remote sensor unresponsive and cooling has stopped.",
               "documentUrl": "https://docs.google.com/document/d/summary/edit",
               "ledgerUrl": "https://docs.google.com/spreadsheets/d/ledger/edit#range=A32"}
    context = {"customerUid": PROFILE["uid"], "customerProfile": deepcopy(PROFILE), "actions": [],
               "transcript": [{"speaker": "caller", "text": "private-transcript-test-marker"}]}
    case = {"reference": "ESC-TEST", "reason": "HIGH_VALUE_REFUND", "route": GROUP, "dispatches": []}
    async with httpx.AsyncClient() as client:
        zd, gmail = Zendesk(client), Gateway(client)
        complaint = await zd.complaint(context, details, tid)
        assert all(v in tenant.ticket["comment"]["body"] for v in (PROFILE["name"], PROFILE["email"], PROFILE["phone"],
                   tid, "7 Test Road", "maps/search", details["documentUrl"], details["ledgerUrl"], "No appointment scheduled"))
        assert "encoded_id" not in complaint
        context["_complaintZendesk"] = complaint
        await send_complaint_mail(gmail, sid, context, tid, complaint, details)
        unscheduled = delivered[-1]
        assert [a.get_content_type() for a in unscheduled.iter_attachments()] == ["text/plain"]
        assert "No appointment scheduled" in unscheduled.get_body(preferencelist=("plain",)).get_content()

        def receipt(name, data, arguments=None):
            return {"tool": name, "success": True, "payload": {"result": data, "arguments": arguments or {}}}

        args = {"ticketId": tid, "slot": SLOT}
        context["actions"] = [
            receipt("create_ticket", {"ticketId": tid}, details),
            receipt("book_dispatch", {**args, "htmlLink": "https://calendar.google.com/calendar/event?eid=slot"}),
            receipt("create_service_document", {"url": details["documentUrl"]}),
            receipt("append_ledger", {"url": details["ledgerUrl"]}),
            receipt("publish_visit_reference", {"url": "https://calendar.google.com/calendar/event?eid=public"}),
        ]
        tenant.stale_update = True
        booking = await zd.booking(context, args)
        assert booking["zendeskTicketId"] == complaint["zendeskTicketId"] and "agent-reviewed" in tenant.ticket["tags"]
        context["actions"].append(receipt("sync_zendesk_booking", booking))
        await send_booking_mail(gmail, sid, args, context, specialist=False)
        assert len(list(delivered[-1].iter_attachments())) == 2

        escalated = await zd.escalate(case, context)
        assert escalated["routingVerified"] and escalated["zendeskTicketId"] == complaint["zendeskTicketId"]
        assert "private-transcript-test-marker" in tenant.ticket["comment"]["body"]
        case["dispatches"].append({"name": "zendesk", "reason": case["reason"], "data": escalated})
        await send_customer_escalation(gmail, sid, case, context)
        assert delivered[-1]["Importance"] == "high" and GROUP in delivered[-1].get_body(preferencelist=("plain",)).get_content()
        for msg in delivered:
            assert msg["To"] == PROFILE["email"] and msg["From"].addresses[0].addr_spec == "shanmukamahith@gmail.com"
            assert [a.addr_spec for a in msg["Cc"].addresses] == ["shanmukamahith@gmail.com", "support@scoped-vylkor.zendesk.com"]
            assert msg["Reply-To"].addresses[0].addr_spec == "shanmukamahith@gmail.com"
            assert "[#ZD-381] (Request #381)" in msg["Subject"] and msg["X-Vylkor-Zendesk-Ticket"] == "ZD-381"
            for mime in ("plain", "html"):
                content = msg.get_body(preferencelist=(mime,)).get_content()
                assert "[FIXTURE-381]" in content and "/hc/requests/381" in content
                assert "mailto:support+idFIXTURE-381@scoped-vylkor.zendesk.com" in content
                assert "/agent/tickets/" not in content and "private-transcript-test-marker" not in content
        assert len({m["Message-ID"] for m in delivered}) == 3 and tenant.requests["POST", "tickets.json"] == 1

        tenant.ticket["encoded_id"] = None
        with pytest.raises(ToolError, match="threading reference"):
            await send_complaint_mail(gmail, sid, context, tid, complaint, details)
        tenant.requester = "new-owner@example.invalid"
        with pytest.raises(ToolError, match="requester"):
            await send_customer_escalation(gmail, sid, case, context)
        assert len(delivered) == 3


async def test_owner_customer_keeps_both_required_copies(desk, tenant, monkeypatch):
    owner = "shanmukamahith@gmail.com"
    profile = {**PROFILE, "email": owner}
    tenant.requester = owner
    captured = []

    async def capture(self, method, url, *, body=None, params=None):
        captured.append(message_from_bytes(base64.urlsafe_b64decode(body["raw"]), policy=policy.default))
        return {"id": "accepted"}

    monkeypatch.setattr(Gateway, "workspace", capture)
    context = {"customerUid": profile["uid"], "customerProfile": profile}
    args = {"appliance": "air conditioner", "issue": "Sensor unresponsive."}
    async with httpx.AsyncClient() as client:
        binding = await Zendesk(client).complaint(context, args, "VKT-OWNER")
        await send_complaint_mail(Gateway(client), "qa-owner", context, "VKT-OWNER", binding, args)
    msg, = captured
    assert msg["To"] == owner
    assert [a.addr_spec for a in msg["Cc"].addresses] == [owner, "support@scoped-vylkor.zendesk.com"]


async def test_zendesk_health_requires_agent_and_ticket_read(desk, tenant, monkeypatch):
    async with httpx.AsyncClient() as client:
        await Zendesk(client).verify_connection()
        monkeypatch.setenv("ZENDESK_SUBDOMAIN", "invalid/path")
        with pytest.raises(ToolError):
            Zendesk(client)
    assert tenant.requests["GET", "users/me.json"] == tenant.requests["GET", "tickets/count.json"] == 1


async def test_concurrent_workers_share_grant_and_refresh_on_rejection(desk):
    issued = 0
    rejected = False
    first_wave = asyncio.Event()
    rejected_requests = 0
    workers = 8

    async def respond(request):
        nonlocal issued, rejected_requests
        if request.url.path == "/oauth/tokens":
            assert json.loads(request.content)["scope"] == TICKET_SCOPE
            issued += 1
            await asyncio.sleep(0)
            return httpx.Response(200, json={"access_token": f"fixture-{issued}", "token_type": "bearer",
                                             "expires_in": TOKEN_SECONDS})
        if rejected and request.headers["Authorization"] == "Bearer fixture-1":
            rejected_requests += 1
            if rejected_requests == workers:
                first_wave.set()
            await asyncio.wait_for(first_wave.wait(), 2)
            return httpx.Response(401)
        if request.url.path == "/api/v2/users/me.json":
            return httpx.Response(200, json={"user": {"id": 11, "role": "agent"}})
        return httpx.Response(200, json={"count": {"value": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        await asyncio.gather(*(Zendesk(client).verify_connection() for _ in range(workers)))
        assert issued == 1
        rejected = True
        await asyncio.gather(*(Zendesk(client).verify_connection() for _ in range(workers)))
        assert issued == 2 and rejected_requests == workers


async def test_refresh_before_expiry_and_after_credential_rotation(desk, monkeypatch):
    current_time = [1000.0]
    monkeypatch.setattr(zendesk, "_monotonic", lambda: current_time[0])
    exchanges = []
    async def respond(request):
        if request.url.path == "/oauth/tokens":
            exchanges.append(json.loads(request.content)["client_id"])
            return httpx.Response(200, json={"token_type": "Bearer", "access_token": f"generated-{len(exchanges)}",
                                             "expires_in": 120})
        assert request.headers["Authorization"] == f"Bearer generated-{len(exchanges)}"
        return httpx.Response(200, json={})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        for t in (1000, 1059, 1060, 1061):
            current_time[0] = t
            await Zendesk(client)._request("GET", "tickets/count.json")
        assert exchanges == ["fixture-client"] * 2
        monkeypatch.setenv("ZENDESK_OAUTH_CLIENT_ID", "rotated-client")
        await Zendesk(client)._request("GET", "tickets/count.json")
        assert exchanges == ["fixture-client", "fixture-client", "rotated-client"]


@pytest.mark.parametrize(("status", "expected"), [(401, 2), (403, 1), (500, 1)])
async def test_write_retries_only_an_explicit_401_preserving_idempotency(desk, status, expected):
    tokens, keys = [], []
    async def respond(request):
        if request.url.path == "/oauth/tokens":
            tokens.append(len(tokens) + 1)
            return httpx.Response(200, json={"token_type": "Bearer", "access_token": f"fixture-{tokens[-1]}"})
        keys.append(request.headers["Idempotency-Key"])
        return httpx.Response(status, json={"error": "sensitive-provider-detail"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ToolError, match=f"HTTP {status}") as err:
            await Zendesk(client)._create("VT-REQUEST", {})
    assert "sensitive-provider-detail" not in str(err.value)
    assert len(tokens) == len(keys) == expected and len(set(keys)) == 1


async def test_oauth_grant_failure_never_forwards_provider_details(desk):
    issued = 0
    async def fail(request):
        nonlocal issued
        issued += 1
        await asyncio.sleep(0)
        assert request.url.path == "/oauth/tokens"
        return httpx.Response(400, json={"error_description": "sensitive-provider-detail"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
        failures = await asyncio.gather(*(Zendesk(client).verify_connection() for _ in range(6)), return_exceptions=True)
        assert issued == 1
        assert all(isinstance(err, ToolError) and "OAuth returned HTTP 400" in str(err) and
                   "sensitive-provider-detail" not in str(err) for err in failures)
        with pytest.raises(ToolError):
            await Zendesk(client).verify_connection()
        assert issued == 2


def test_legacy_api_token_configuration_does_not_enable_oauth(desk, monkeypatch):
    monkeypatch.delenv("ZENDESK_OAUTH_CLIENT_SECRET")
    monkeypatch.setenv("ZENDESK_API_TOKEN", "legacy-fixture")
    monkeypatch.setenv("ZENDESK_EMAIL", "agent@example.invalid")
    assert not zendesk.enabled()


async def test_frustrated_customer_can_choose_to_request_supervisor_for_existing_booking(desk, tenant, monkeypatch):
    sid, receipt, _ = await book(desk, monkeypatch)
    assert receipt["zendeskTicketId"] == "381"
    lookup = await desk.invoke(sid, "get_ticket_status", {"ticket_id": "#ZD-381"})
    assert lookup["zendeskVerified"] and lookup["zendeskStatus"] == "open"
    tenant.group, tenant.group_id = "Frontline Escalation Supervisor", 96
    original_notify = Desk._notify
    async def notify(self, channel, doc):
        if channel == "zendesk":
            return await original_notify(self, channel, doc)
        return {"externalId": channel + "-verified"}
    monkeypatch.setattr(Desk, "_notify", notify)
    await desk.input_text(sid, "I am furious about the service.", turn_id="first")
    call = await desk.input_text(sid, "I am still angry about the service.", turn_id="second")
    assert not call["escalation"]
    call = await desk.input_text(sid, "I want to speak to a supervisor.", turn_id="explicit")
    case = call["escalation"]
    assert case["route"] == tenant.group and case["routingStatus"] == "verified"
    assert case["zendeskTicketId"] == "381" and tenant.ticket["group_id"] == tenant.group_id
    assert tenant.requests["POST", "tickets.json"] == tenant.requests["PUT", "tickets/381.json"] == 1
    assert tenant.ticket["priority"] == "urgent" and {"human-request", "technical-specialist-visit"} <= set(tenant.ticket["tags"])


@pytest.mark.parametrize("our_pairing", [True,False])
async def test_only_exact_phone_requester_audit_can_restore_prior_queue(desk, tenant, monkeypatch, our_pairing):
    provider=Zendesk(httpx.AsyncClient())
    row={"id": 72, "group_id": 31, "requester_id": 88, "updated_at": "2026-12-06T01:00:00Z",
         "external_id": "ESC-TEST", "priority": "urgent"}
    events=[{"type":"Change","field_name":"group_id","previous_value":"77","value":"31"},
            {"type":"Change","field_name":"requester_id","previous_value":"7","value":"88"},
            {"type":"Comment","public":False,"body":"Phone verification: Customer paired to this existing call." if our_pairing else "Reassigned by an operator."}]
    writes=[]
    async def request(method,path,**kw):
        if path=="tickets/72/audits.json":
            return {"audits":[{"id": 57,"created_at":row["updated_at"],"via":{"channel":"api"},"events":events}]}
        if path=="tickets/72.json" and method=="PUT":
            update=kw["body"]["ticket"]
            assert update["safe_update"] and update["updated_stamp"]==row["updated_at"]
            writes.append(update)
            return {"ticket":row}
        if path=="tickets/72.json":
            return {"ticket":{**row,"group_id":77}}
        assert path=="users/88.json"
        return {"user":{"id":88,"email":PROFILE["email"]}}
    monkeypatch.setattr(provider,"_request",request)
    try:
        if our_pairing:
            assert (await provider._restore_pairing_group(row,77,PROFILE["email"]))["group_id"]==77
            assert len(writes)==1
        else:
            with pytest.raises(ToolError,match="outside"):
                await provider._restore_pairing_group(row,77,PROFILE["email"])
            assert writes==[]
    finally:
        await provider.client.aclose()


@pytest.mark.parametrize("code", (401, 402, 403))
async def test_booked_visit_completes_workspace_and_email_during_tenant_denial(desk, monkeypatch, code):
    original = httpx.AsyncClient
    denied = httpx.MockTransport(lambda _: httpx.Response(code, json={"error":"access denied"}))
    monkeypatch.setattr(service.httpx, "AsyncClient", lambda **kw: original(transport=denied, **kw))
    sid, receipt, mails = await book(desk, monkeypatch)
    assert receipt["success"] and receipt["bookingVerified"] and receipt["messageId"] and receipt["dispatchMessageId"]
    assert not receipt.get("zendeskTicketId")
    stored = await desk.store.get(sid)
    fallback = next(a["payload"]["result"] for a in stored["actions"] if a["tool"] == "sync_zendesk_booking")
    assert fallback["ticketingMode"] == "FIRESTORE NATIVE" and fallback["ticketId"] == receipt["ticketId"]
    assert len(mails) == 2
