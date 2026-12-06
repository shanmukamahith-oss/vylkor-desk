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
    "record_call_turn",
    "get_ticket_status",
    "get_phone_handoff",
    "diagnose_or_reset_appliance",
    "book_technician_visit",
    "escalate_to_supervisor",
    "end_phone_call",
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
        assert client.post(path + "/takeover", json={}, headers=portal).status_code == 200
        assert (
            client.post(path + "/message", json={"text": "I can hear you."}, headers=portal).status_code
            == 200
        )
        held = call("get_phone_handoff", {})
        assert (
            held["supervisorMessage"] == "I can hear you."
            and held["supervisorMessageId"]
            and held["callerConnected"]
        )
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
