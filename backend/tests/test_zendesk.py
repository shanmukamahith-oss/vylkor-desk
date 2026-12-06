"""Customer-bound Zendesk Support v2 contracts with instrumented HTTP and actual Desk entry points."""
from collections import Counter
from copy import deepcopy
import json

import httpx
import pytest

from backend import service
from backend.service import Desk
from backend.storage import MemoryStore
from vylkor_mcp import ToolError, ToolHub
from vylkor_mcp.mail import booking_message
from vylkor_mcp.zendesk import Zendesk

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
        "ZENDESK_EMAIL": "agent@example.invalid", "ZENDESK_API_TOKEN": "fixture",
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
        self.requester = PROFILE["email"]
        self.group_exists = True
        self.group = GROUP
        self.group_id = 77
        self.fail_create_after_commit = False

    def respond(self, request):
        path = request.url.path.removeprefix("/api/v2/")
        self.requests[request.method, path] += 1
        assert request.url.host == "scoped-vylkor.zendesk.com"
        assert request.headers["Authorization"].startswith("Basic ")
        if path == "users/me.json":
            result = {"user": {"id": 11, "role": "agent", "active": True}}
        elif path == "tickets/count.json":
            result = {"count": {"value": 9}}
        elif path == "users/12.json":
            result = {"user": {"id": 12, "email": self.requester}}
        elif path == "groups/autocomplete.json":
            assert request.url.params["name"] == self.group
            result = {"groups": [{"id": self.group_id, "name": self.group}] if self.group_exists else []}
        elif path == "tickets.json" and request.method == "POST":
            assert request.headers["Idempotency-Key"]
            self.ticket = {**json.loads(request.content)["ticket"], "id": 381, "status": "open", "requester_id": 12,
                           "updated_at": "2098-12-02T06:00:00Z"}
            if self.fail_create_after_commit:
                raise httpx.ReadTimeout("controlled response loss")
            result = {"ticket": self.ticket}
        elif path == "tickets/381.json":
            if request.method == "PUT":
                body = json.loads(request.content)["ticket"]
                assert body["safe_update"] and body["updated_stamp"] == self.ticket["updated_at"]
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
    async def workspace(self, name, args, sid):
        if name == "book_dispatch":
            return {"eventId": "event", "ticketId": args["ticketId"], "slot": args["slot"],
                    "htmlLink": "https://calendar.google.com/calendar/event?eid=slot"}
        if name == "publish_visit_reference":
            return {"eventId": "ref-event", "url": "https://calendar.google.com/calendar/event?eid=public"}
        if name == "append_ledger":
            return {"updatedRange": "Service!A3:D3", "url": "https://docs.google.com/spreadsheets/d/ledger/edit"}
        if name == "create_service_document":
            return {"documentId": "summary", "url": "https://docs.google.com/document/d/summary/edit",
                    "policySource": {"url": "https://docs.google.com/document/d/sop/edit"}}
        assert name in {"send_receipt", "send_dispatch"}
        mails[name] = booking_message(sid, args, self.context, specialist=name == "send_dispatch")
        return {"messageId": "msg-" + name}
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
        assert msg["Cc"].addresses[0].addr_spec == "shanmukamahith@gmail.com"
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


@pytest.mark.parametrize("group_exists", [True, False])
async def test_urgent_supervisor_ticket_and_queue_require_readback(desk, tenant, monkeypatch, group_exists):
    tenant.group_exists = group_exists
    original = Desk._notify
    async def notify(self, channel, doc):
        if channel == "zendesk":
            return await original(self, channel, doc)
        return {"externalId": channel + "-verified"}
    monkeypatch.setattr(Desk, "_notify", notify)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.input_text(sid, "I request a refund of Rs. 5000")
    assert tenant.requests["POST", "tickets.json"] == 0
    call = await desk.input_text(sid, "My refund amount is Rs. 6500")
    route = call["escalation"]
    assert route["route"] == GROUP and route["alertAccepted"]
    zd = next(d for d in route["dispatches"] if d["name"] == "zendesk")
    assert zd["success"] is group_exists and zd["externalId"] == "ZD-381"
    assert tenant.ticket["priority"] == "urgent" and {"refund-over-5000", "billing-refund-supervisor"} <= set(tenant.ticket["tags"])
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
    assert receipt["bookingVerified"] and receipt["status"] == "partial" and "zendeskTicketId" not in receipt
    assert all("Pending verification" in m.get_body(preferencelist=("plain",)).get_content() for m in mails.values())
    await desk.invoke(sid, "book_service_visit", {"appliance": "television", "slot": SLOT})
    assert tenant.requests["POST", "tickets.json"] == 1


async def test_zendesk_health_requires_agent_and_ticket_read(desk, tenant, monkeypatch):
    async with httpx.AsyncClient() as client:
        await Zendesk(client).verify_connection()
        monkeypatch.setenv("ZENDESK_SUBDOMAIN", "invalid/path")
        with pytest.raises(ToolError):
            Zendesk(client)
    assert tenant.requests["GET", "users/me.json"] == tenant.requests["GET", "tickets/count.json"] == 1
