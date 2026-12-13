import secrets
import time

import pytest
from fastapi.testclient import TestClient

from backend import customer_auth as auth
from backend.main import create_app
from backend.storage import MemoryStore

KEY = "local-integration-" + secrets.token_hex(20)
TOOLS = {
    "lookup_caller_profile",
    "verify_phone_contact",
    "record_call_turn",
    "create_ticket",
    "get_ticket_status",
    "get_available_visit_slots",
    "get_phone_handoff",
    "diagnose_or_reset_appliance",
    "send_appliance_remote_command",
    "book_technician_visit",
    "schedule_callback",
    "escalate_to_supervisor",
    "end_phone_call",
    "record_first_contact_fix",
}


def signed(store, client, monkeypatch):
    cookie = secrets.token_urlsafe(32)
    who = {"uid": "test-supervisor", "email": "owner@example.net", "name": "Owner"}
    monkeypatch.setenv("VYLKOR_SUPERVISOR_ACCOUNT", who["email"])
    store.resources["customer_sessions", auth.hashlib.sha256(cookie.encode()).hexdigest()] = {
        **who,
        "expires": time.time() + 120,
        "revoked": False,
    }
    store.resources["users", who["uid"]] = {**who, "phone": "+12025550144"}
    client.cookies.set(auth.SESSION, auth.signed("session", cookie, 120))
    return {"Origin": "https://testserver", "X-CSRF-Token": auth.mac("csrf", cookie)}


def test_authenticated_streamable_mcp_and_phone_ownership(monkeypatch):
    monkeypatch.setenv("VYLKOR_MCP_TOKEN", KEY)
    store = MemoryStore()
    with TestClient(create_app(store), base_url="https://testserver") as client:
        rpc_headers = {
            "Accept": "application/json, text/event-stream",
            "X-Vylkor-MCP-Key": KEY,
            "X-Vylkor-Call": "test-phone-1",
            "X-Vylkor-ANI": "+12025550144",
            "X-Vylkor-Turn": "1",
        }

        def rpc(method, params, headers=None):
            return client.post(
                "/mcp",
                headers=rpc_headers if headers is None else headers,
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            )

        def call(name, args=None):
            result = rpc("tools/call", {"name": name, "arguments": args or {}}).json()["result"]
            if result.get("isError"):
                return {"error": result["content"][0]["text"]}
            return result["structuredContent"]

        assert rpc("tools/list", {}, {}).status_code == 401
        assert client.get("/mcp").status_code == 401
        idle_stream = client.get("/mcp", headers={"X-Vylkor-MCP-Key": KEY, "Accept": "text/event-stream"})
        assert idle_stream.status_code == 405 and idle_stream.headers["allow"] == "POST"
        init = rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "vylkor-test", "version": "1"},
            },
        )
        assert init.json()["result"]["serverInfo"]["name"] == "Vylkor Desk telephone service"
        assert {tool["name"] for tool in rpc("tools/list", {}).json()["result"]["tools"]} == TOOLS
        assert call("get_phone_handoff")["status"] == "no_call" and not store.docs
        assert call("end_phone_call")["status"] == "no_call" and not store.docs
        assert "error" in call("get_ticket_status")
        portal = signed(store, client, monkeypatch)
        assert call("lookup_caller_profile")["recognized"] is True
        digits = client.post("/api/me/phone-code", headers=portal).json()["code"]
        assert call("record_call_turn", {"utterance": digits})["status"] == "active"
        assert call("lookup_caller_profile", {"verification_code": digits})["verified"]
        state = next(iter(store.docs.values()))
        assert digits not in str(state) and state["customerUid"] == "test-supervisor"
        assert "error" in call("record_call_turn", {"utterance": "different input on same turn"})
        rpc_headers["X-Vylkor-Call"] = "different-call"
        assert call("lookup_caller_profile", {"verification_code": digits})["verified"] is False
        rpc_headers["X-Vylkor-Call"] = "test-phone-1"
        rpc_headers["X-Vylkor-ANI"] = "+12025550145"
        assert "error" in call("end_phone_call")
        rpc_headers["X-Vylkor-ANI"] = "+12025550144"
        assert call("end_phone_call")["status"] == "completed"
        assert "error" in call("lookup_caller_profile")


def test_anonymous_high_refund_in_supervisor_inbox(monkeypatch):
    monkeypatch.setenv("VYLKOR_MCP_TOKEN", KEY)
    store = MemoryStore()
    with TestClient(create_app(store), base_url="https://testserver") as client:
        portal = signed(store, client, monkeypatch)

        def call(name, args):
            res = client.post(
                "/mcp",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "X-Vylkor-MCP-Key": KEY,
                    "X-Vylkor-Call": "regional-platform-4",
                    "X-Vylkor-Turn": "4",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": args},
                },
            )
            return res.json()["result"]["structuredContent"]

        case = call("record_call_turn", {"utterance": "I want a refund of 150000 rupees."})
        assert case["queue"] == "Billing & Refund Supervisor"
        path = "/api/supervisor/escalations/" + case["reference"]
        assert client.get("/api/supervisor/inbox").json()["items"][0]["ref"] == case["reference"]
        detail = client.get(path).json()
        assert detail["canEmail"] is False and detail["updates"] == []
        denied = client.post(path + "/takeover", json={}, headers=portal)
        assert denied.status_code == 409 and "verified email" in denied.json()["detail"]
        assert client.post(path + "/message", json={"text":"Private case update"}, headers=portal).status_code >= 400
        held = call("get_phone_handoff", {})
        assert not held.get("supervisorMessage") and held["callerConnected"]
        assert call("end_phone_call", {})["callerConnected"] is False


def test_verification_digits_are_private_and_monetary_amounts_keep_routing():
    from backend.phone import private_transcript

    assert private_transcript("मेरा कोड 123456 है") == "मेरा कोड [private digits] है"
    assert (
        private_transcript("refund 150000 rupees, my code is 123456")
        == "refund 150000 rupees, my code is [private digits]"
    )
    assert (
        private_transcript("It's one two three four five six", "Please say your code")
        == "It's [private digits]"
    )


@pytest.mark.parametrize(
    "utterance, expected_queue",
    [
        ("My refund is exactly 5000 rupees.", None),
        ("I request a refund of 5001 rupees.", "Billing & Refund Supervisor"),
        ("My AC is sparking and smells like burning.", "Safety & Field Emergency Supervisor"),
    ],
)
async def test_voice_and_phone_transcript_policy_agree(utterance, expected_queue):
    from backend.phone import PhoneCall
    from backend.service import Desk

    desk = Desk(MemoryStore())
    web = await desk.create()
    web_turn = await desk.input_text(web["id"], utterance, "web-turn-1")
    telephone = PhoneCall(desk, "parity-call", "", "1")
    phone_turn = await telephone.caller_turn(utterance, "")
    assert (web_turn["escalation"] or {}).get("route") == phone_turn.get("queue") == expected_queue
    assert web_turn["status"] == phone_turn["status"]


@pytest.mark.parametrize("words,expected", [
    ("Thank you for the help, I appreciate it, bye.", True),
    ("No, nothing else, thanks.", True), ("That’s all for today.", True),
    ("I have no further questions. Goodbye.", True), ("No further questions for today, thanks.", True),
    ("I have no further questions about that. Can I book a visit?", False),
    ("I have no further questions. Goodbye, but first check my ticket.", False),
    ("Dhanyavaad!", True), ("நன்றி!", True), ("धन्यवाद", True),
    ("Thanks, but the AC is still leaking.", False), ("Thanks! Where can I find the ticket?", False),
    ("Could you say goodbye to the technician for me?", False), ("Goodbye for now, but first check my ticket", False),
])
def test_finished_caller_keeps_the_full_followup(words, expected):
    from backend.phone import finished_caller
    assert finished_caller(words) is expected


async def test_phone_uses_requested_relative_date_and_confirmed_offer(monkeypatch):
    from datetime import datetime, timedelta
    from vylkor_mcp.common import IST
    from backend.phone import PhoneCall
    from backend.service import Desk, DeskError

    desk = Desk(MemoryStore())
    call = PhoneCall(desk, "dated-offer", "+12025550144", "1")
    result = await call.caller_turn("I need a technician tomorrow at 3 PM for my AC.", "")
    assert datetime.fromisoformat(result["serviceTimeIST"]).date() == datetime.now(IST).date()
    slot = datetime.fromisoformat(result["requestedSlotIST"])
    assert slot.date() == datetime.now(IST).date() + timedelta(days=1) and slot.hour == 15
    old_args = {"appliance": "AC", "issue": "Warm air", "slot": "2002-01-02T15:00:00+05:30"}
    with pytest.raises(DeskError, match="Verify"):
        await call.action("prepare_service_visit", old_args)
    await desk.store.update(call.sid, lambda doc: doc.update(customerUid="test-member"))
    invocations = []

    async def invoke(sid, name, args, *, call_id):
        invocations.append((name, args, call_id))
        return {"success": True}

    original_invoke = desk.invoke
    monkeypatch.setattr(desk, "invoke", invoke)
    await call.action("prepare_service_visit", old_args)
    requested_args = {**old_args, "slot": result["requestedSlotIST"]}
    assert invocations[-1][1] == requested_args
    await desk.store.update(call.sid, lambda doc: doc.update(_visitOffer={"arguments": requested_args}))
    call.turn = "2"
    await call.caller_turn("Yes, please book that visit.", "May I confirm the visit?")
    await call.action("book_service_visit", old_args)
    assert invocations[-1] == ("book_service_visit", requested_args, "cx-2-book_service_visit")
    call.turn = "3"
    await call.caller_turn("Can you tell me how to open a ticket?", "")
    monkeypatch.setattr(desk, "invoke", original_invoke)
    with pytest.raises(DeskError, match="complaint"):
        await call.action("create_ticket", {"appliance": "AC", "issue": "Warm air"})
    call.turn = "4"
    await call.caller_turn("Please file a complaint for my AC.", "")
    monkeypatch.setattr(desk, "invoke", invoke)
    await call.action("create_ticket", {"appliance": "AC", "issue": "Warm air"})
    assert invocations[-1][0] == "create_ticket"


async def test_phone_availability_previews_before_pairing_and_requires_an_actual_recorded_turn(monkeypatch):
    from backend.phone import PhoneCall
    from backend.service import Desk, DeskError

    desk = Desk(MemoryStore())
    call = PhoneCall(desk, "availability-call", "", "1")
    words = "రేపు అందుబాటులో ఉన్న సమయాలు చెప్పండి"
    await call.caller_turn(words, "")
    from backend.phone_runtime import LiveTools
    from unittest.mock import AsyncMock
    monkeypatch.setattr(LiveTools, "dispatch_busy", AsyncMock(return_value=[]))
    preview = await call.action("get_available_visit_slots", {"date": "tomorrow"})
    assert preview["slots"] and preview["held"] is False
    await desk.store.update(call.sid, lambda doc: doc.update(customerUid="paired-availability-user"))

    async def availability(sid, date, caller_id, caller_text):
        assert (sid, date, caller_id, caller_text) == (call.sid, "tomorrow", "cx-1", words)
        return {"status": "ok", "slots": [{"localTime": "10:00 AM"}]}

    monkeypatch.setattr(desk, "available_visit_slots", availability)
    assert (await call.action("get_available_visit_slots", {"date": "tomorrow"}))["slots"]
    call.turn = "2"
    with pytest.raises(DeskError, match="Record"):
        await call.action("get_available_visit_slots", {"date": "tomorrow"})


@pytest.mark.parametrize("option", list("1234567"))
async def test_real_ces_keypad_envelope_selects_service_with_continued_conversation(option):
    from backend.phone import PhoneCall
    from backend.service import Desk

    desk = Desk(MemoryStore())
    call = PhoneCall(desk, "keypad-" + option, "", "1")
    response = await call.caller_turn(f"<context>user pressed {option} on keypad.</context>", "")
    assert response["selectedOption"] == option
    doc = await desk.store.get(call.sid)
    assert doc["serviceMenu"]["option"] == option and len([t for t in doc["transcript"] if t["speaker"] == "caller"]) == 1
    if option in {"5", "6"}:
        expected = "Technical Specialist Priority Desk" if option == "5" else "Frontline Escalation Supervisor"
        assert response["queue"] == expected and response["priority"] == "urgent"
        assert response["announcePriority"] and response["callerConnected"] and response["reference"].startswith("ESC-")
        assert not response["customerAlertAccepted"] and not doc.get("_phoneEnded")
        later = PhoneCall(desk, "keypad-" + option, "", "2")
        reply = await later.caller_turn("What is my reference?", "Can I help you with anything else?")
        assert reply["reference"] == response["reference"] and not reply["announcePriority"]
    assert "prepareTransfer" not in response and "destination" not in response


async def test_real_keypad_challenge_pairs_account_without_becoming_a_menu_choice(monkeypatch):
    from backend.phone import PhoneCall
    from backend.service import Desk

    desk = Desk(MemoryStore())
    phone = PhoneCall(desk, "keypad-pairing", "+12025550144", "2")
    uid, digits = "test-user", "123405"
    desk.store.resources["users", uid] = {"uid": uid, "phone": phone.ani, "name": "Sam Demo"}
    desk.store.resources["vylkor_phone_codes", uid] = {
        "digest": auth.mac("phone-code", uid + "|" + phone.ani + "|" + digits), "expires": int(time.time()) + 120}
    result = await phone.caller_turn("<context>user pressed " + digits + "# on keypad.</context>", "")
    doc = await desk.store.get(phone.sid)
    assert doc["customerUid"] == uid and result["firstName"] == "Sam" and result["verifiedAccount"]
    assert digits not in str(doc) and "selectedOption" not in result


@pytest.mark.parametrize(("choice", "target"), [
    ("Could you connect me to a technical specialist now?", "specialist"),
    ("Please transfer my call to the supervisor.", "supervisor"),
])
async def test_complete_spoken_human_choice_is_consent_not_an_offer(choice, target):
    from backend.phone import PhoneCall
    from backend.service import Desk, DeskError

    desk = Desk(MemoryStore())
    phone = PhoneCall(desk, "spoken-" + target, "", "1")
    offer = await phone.caller_turn("I already tried those checks and it still doesn't work.", "")
    assert offer["offerHumanChoice"] and "prepareTransfer" not in offer
    phone.turn = "2"
    result = await phone.caller_turn(choice, "Would you like a technical specialist or a supervisor?")
    assert result["priority"] == "urgent" and result["announcePriority"] and result["callerConnected"]
    assert result["queue"] == ("Technical Specialist Priority Desk" if target == "specialist" else "Frontline Escalation Supervisor")


async def test_model_cannot_open_an_unsolicited_supervisor_case_from_a_reference_label():
    from backend.phone import PhoneCall
    from backend.service import Desk, DeskError

    desk = Desk(MemoryStore())
    phone = PhoneCall(desk, "case-label", "", "1")
    result = await phone.caller_turn("My previous test was labeled supervisor. What are the menu options?", "")
    assert "queue" not in result
    with pytest.raises(DeskError, match="Ask the caller"):
        await phone.action("escalate_to_supervisor", {"reason": "MANUAL_REQUEST"})
    assert not (await desk.store.get(phone.sid)).get("escalation")


async def test_parallel_specialist_case_is_announced_only_on_the_new_request():
    from backend.phone import PhoneCall
    from backend.service import Desk

    desk = Desk(MemoryStore())
    phone = PhoneCall(desk, "both-priority-routes", "", "1")
    supervisor = await phone.caller_turn("6", "")
    phone.turn = "2"
    specialist = await phone.caller_turn("5", "")
    assert specialist["reference"] != supervisor["reference"] and specialist["announcePriority"]
    phone.turn = "3"
    followup = await phone.caller_turn("Can you suggest another safe step?", "")
    assert followup["reference"] == specialist["reference"] and not followup["announcePriority"]


async def test_paired_phone_can_schedule_a_portal_callback_after_urgent_followup(monkeypatch):
    from unittest.mock import AsyncMock
    from backend import callbacks
    from backend.phone import PhoneCall
    from backend.service import Desk

    desk = Desk(MemoryStore())
    phone = PhoneCall(desk, "paired-priority-callback", "+12025550144", "1")
    profile = {"uid": "member", "name": "Sam", "email": "sam@example.net", "phone": phone.ani}
    code = "158302"
    desk.store.resources["users", profile["uid"]] = profile
    desk.store.resources["vylkor_phone_codes", profile["uid"]] = {
        "digest": auth.mac("phone-code", "|".join((profile["uid"], phone.ani, code))),
        "expires": int(time.time()) + 120,
    }
    assert (await phone.lookup(code))["verified"]
    case = await phone.caller_turn("5", "")
    assert case["callerConnected"]
    phone.turn = "2"
    scheduled = AsyncMock(side_effect=lambda store, uid, body, **kw: {
        "id": "callback-case", "slot": body.slot, "calendarUrl": "https://calendar.google.com/example",
        "emailSent": True, "emailStatus": "accepted",
    })
    monkeypatch.setattr(callbacks, "schedule", scheduled)
    followup = await phone.caller_turn("Please call me in two minutes about my refrigerator.", "")
    receipt = followup["callbackReceipt"]
    assert receipt["id"] == "callback-case" and receipt["status"] == "scheduled"
    assert "portal" in receipt["deliveryDetails"] and "Calendar invite" in receipt["deliveryDetails"]
    assert followup["callerConnected"] and followup["reference"] == case["reference"]
    scheduled.assert_awaited_once()
