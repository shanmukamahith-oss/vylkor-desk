from collections import Counter
import asyncio

import pytest

from backend.service import Desk, DeskError
from backend.storage import MemoryStore
from vylkor_mcp import ToolError


class StoreDouble(MemoryStore):
    # Controlled storage double for exercising the live orchestration path.
    name = "firestore"


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    for name in ["ZENDESK_SUBDOMAIN", "ZENDESK_OAUTH_TOKEN", "HOME_BRIDGE_URL"]:
        monkeypatch.delenv(name, raising=False)
    return Desk(StoreDouble())


async def test_real_mode_fails_closed_without_firestore(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    monkeypatch.delenv("HOME_BRIDGE_URL", raising=False)
    desk = Desk(MemoryStore())
    sid = (await desk.create(live=True))["id"]
    outcome = await desk.invoke(sid, "check_appliance_sensors", {"appliance": "AC"})
    assert not outcome["success"] and not outcome["externalId"] and "Firestore" in outcome["error"]


async def test_device_tickets_reloaded_across_instances(live):
    sid = (await live.create(live=True))["id"]
    args = {"appliance": "AC"}
    initial = await live.invoke(sid, "check_appliance_sensors", args, call_id="obs1")
    reset = await live.invoke(sid, "soft_reset_appliance", args, call_id="cmd1")
    other = Desk(live.store)
    repeated = await other.invoke(sid, "soft_reset_appliance", args, call_id="cmd2")
    observed = await other.invoke(sid, "check_appliance_sensors", args, call_id="obs2")
    assert initial["sensors"]["fault"] and observed["sensors"]["fault"] is None
    assert reset == repeated and reset["resetCount"] == observed["resetCount"] == 1
    assert reset["physicalTelemetry"] is False and reset["provider"] == "LIVE GCP FIRESTORE"
    with pytest.raises(DeskError, match="different prior"):
        await other.invoke(sid, "check_appliance_sensors", {"appliance": "washing machine"}, call_id="cmd2")
    ticket = await live.invoke(sid, "create_ticket", {"appliance": "AC", "issue": "low cooling"})
    updated = await other.invoke(sid, "update_ticket", {"ticketId": ticket["ticketId"], "note": "Service requested"})
    assert updated["success"] and updated["noteId"] and ticket["provider"] == "Firestore ticketing"
    assert live.store.resources["vylkor_tickets", ticket["ticketId"]]["notes"][0]["text"] == "Service requested"


@pytest.mark.parametrize("failed_step", [None, "send_receipt", "create_service_document"])
async def test_composite_booking_is_atomic_and_never_replays(failed_step, live, monkeypatch):
    counts = Counter()
    reached, resume = asyncio.Event(), asyncio.Event()
    async def tools(self, name, args, sid):
        counts[name] += 1
        assert "caller@example.org" not in str(args)
        if name == "book_dispatch":
            reached.set()
            await resume.wait()
            return {"eventId": "calendar42", "slot": args["slot"], "ticketId": args["ticketId"], "htmlLink": "https://calendar.google.com/event?eid=42"}
        if name == "append_ledger":
            return {"rowNumber": 13, "updatedRange": "Service!A13:D13", "url": "https://docs.google.com/spreadsheets/d/s/edit#gid=0&range=A13"}
        if name == failed_step:
            raise ToolError("The requested provider artifact could not be verified.")
        if name == "create_service_document":
            return {"documentId": "doc42", "url": "https://docs.google.com/document/d/doc42/edit",
                    "policySource": {"documentId": "ac-doc", "url": "https://docs.google.com/document/d/ac-doc/edit"}}
        assert name == "send_receipt"
        return {"messageId": "gmail42", "recipient": "sensitive-config@demo.invalid"}
    monkeypatch.setattr("backend.service.ToolHub.execute", tools)
    sid = (await live.create(live=True))["id"]
    slot = "2099-12-06T10:00:00+05:30"
    args = {"appliance": "AC", "slot": slot}
    job = asyncio.create_task(live.invoke(sid, "book_service_visit", args, call_id="book-id"))
    await reached.wait()
    with pytest.raises(DeskError, match="in progress"):
        await Desk(live.store).invoke(sid, "book_service_visit", args, call_id="repeated-id")
    resume.set()
    result = await job
    assert result["success"] is (failed_step is None)
    assert result["status"] == ("partial" if failed_step else "success")
    if failed_step == "create_service_document":
        assert result["policySource"] is None and "policy document could not be verified" in result["confirmation"]
    else:
        assert result["policySource"]["documentId"] == "ac-doc"
    assert result["bookingVerified"] and result["eventId"] == "calendar42" and result["rowNumber"] == 13
    assert len(result["steps"]) == 5
    repeated = await Desk(live.store).invoke(sid, "book_dispatch", {"ticketId": result["ticketId"], "slot": slot})
    assert repeated == result and all(n == 1 for n in counts.values())
    current = await live.get(sid)
    assert "sensitive-config@" not in str(current)
    health = await live.store.provider_proofs()
    assert {"sheets", "calendar", "firestore", "ticketing"} <= health.keys()
    assert ("gmail" in health) is (failed_step != "send_receipt")
    assert ({"docs", "drive"} <= health.keys()) is (failed_step != "create_service_document")
    assert health["calendar"]["externalId"] == "calendar42"
    assert set(health["calendar"]) == {"provider", "externalId", "timestamp", "sourceMode"}
    with pytest.raises(DeskError, match="matching verified Calendar"):
        await live.invoke(sid, "send_receipt", {"ticketId": result["ticketId"], "slot": "2099-12-07T12:00:00+05:30"})


@pytest.mark.parametrize("phrase,expected", [
    ("refund ₹6,500 please", "HIGH_VALUE_REFUND"), ("The unit is giving an electric shock", "SAFETY_HAZARD"),
    ("Let me speak to a human agent", "MANUAL_REQUEST")])
async def test_routing_inbox_and_takeover_stream_across_service_instances(phrase, expected, live, monkeypatch):
    seen = []
    arrived = asyncio.Event()
    async def notify(self, channel, doc):
        seen.append(channel)
        if len(seen) == 2:
            arrived.set()
        await asyncio.wait_for(arrived.wait(), 2)
        return {"externalId": channel + "42", "url": "https://docs.google.com/spreadsheets/d/s" if channel == "ledger" else None}
    monkeypatch.setattr(Desk, "_notify", notify)
    sid = (await live.create(live=True))["id"]
    second = Desk(live.store)
    stream = second.watch_inbox()
    assert await anext(stream) == []
    first = await live.input_text(sid, phrase, wait_dispatch=False)
    first_ref = first["escalation"]["reference"]
    queue = await asyncio.wait_for(anext(stream), 1)
    assert queue[0]["sessionId"] == sid and queue[0]["reason"] == expected
    routed = await live.escalate(sid)
    assert sorted(seen) == ["gmail", "ledger"] and routed["escalation"]["routingStatus"] == "verified"
    assert routed["escalation"]["alertAccepted"] and first_ref == routed["escalation"]["reference"]
    again = await second.invoke(sid, "escalate_to_supervisor", {"reason": expected})
    assert again["success"] and again["externalId"] == first_ref and len(seen) == 2
    assert any(a["tool"] == "escalate_to_supervisor" and a["status"] == "Escalated" for a in routed["actions"])
    wait = await live.input_text(sid, "I am still here", turn_id="new")
    assert wait["status"] == "escalated"
    assert (await second.escalation_by_reference(first_ref))["revision"] == wait["revision"]
    taken = await second.takeover(sid)
    assert taken["escalation"]["status"] == "accepted"
    assert (await live.supervisor_text(sid, "I am reviewing this."))["transcript"][-1]["speaker"] == "supervisor"
    await second.resolve(sid)
    assert (await live.inbox())[0]["status"] == "resolved"
    await stream.aclose()


async def test_escalation_failure_is_explicit_callback_can_be_added_once(live, monkeypatch):
    calls = Counter()
    async def notify(self, channel, doc):
        calls[channel] += 1
        if channel == "gmail":
            raise ToolError("Provider timed out. Reconcile before retrying.")
        return {"externalId": channel}
    monkeypatch.setattr(Desk, "_notify", notify)
    sid = (await live.create(live=True))["id"]
    state = await live.escalate(sid)
    assert state["escalation"]["routingStatus"] == "partial" and not state["escalation"]["alertAccepted"]
    assert "unverified" in state["escalation"]["confirmation"]
    await live.escalate(sid, callback=True)
    await live.escalate(sid, callback=True)
    assert calls == {"gmail": 1, "ledger": 1, "calendar": 1}


async def test_live_typed_multiturn_booking_and_voice_upgrade(live, monkeypatch):
    calls = []
    async def provider(self, name, args, sid):
        calls.append(name)
        if name == "book_dispatch":
            return {"eventId": "evt-42", "slot": args["slot"], "ticketId": args["ticketId"]}
        if name == "append_ledger":
            return {"updatedRange": "Service!A2:D2", "rowNumber": 2}
        if name == "create_service_document":
            return {"documentId": "doc-42"}
        assert name == "send_receipt"
        return {"messageId": "mail-42"}
    monkeypatch.setattr("backend.service.ToolHub.execute", provider)
    sid = (await live.create(live=True))["id"]
    ask = await live.message(sid, "Book me a technician for my AC")
    assert "day and time" in ask["transcript"][-1]["text"]
    ambiguous = await live.message(sid, "tomorrow at 10")
    assert not calls and not ambiguous["actions"]
    booked = await live.message(sid, "10 AM please")
    assert set(calls) == {"book_dispatch", "append_ledger", "create_service_document", "send_receipt"}
    assert "Visit confirmed" in booked["transcript"][-1]["text"] and "evt-42" in booked["transcript"][-1]["text"]
    assert "Ledger row 2" in booked["transcript"][-1]["text"]
    assert await live.start_voice(sid)
    assert not await Desk(live.store).start_voice(sid)


async def test_thresholds_verified_before_typed_or_model_escalation(live, monkeypatch):
    async def accept(self, channel, doc):
        return {"externalId": channel + "-42"}
    monkeypatch.setattr(Desk, "_notify", accept)
    sid = (await live.create(live=True))["id"]
    low = await live.message(sid, "I request a refund of 4500")
    assert low["status"] == "active" and not low["escalation"]
    with pytest.raises(DeskError, match="threshold"):
        await live.invoke(sid, "escalate_to_supervisor", {"reason": "HIGH_VALUE_REFUND"}, call_id="low-refund")
    assert not await live.inbox()
    high = await live.message(sid, "I request a refund of 5500")
    assert high["escalation"]["reason"] == "HIGH_VALUE_REFUND" and not await live.start_voice(sid)
    ok = await live.invoke(sid, "escalate_to_supervisor", {"reason": "HIGH_VALUE_REFUND"}, call_id="r1")
    assert ok["success"]
    with pytest.raises(DeskError, match="different prior"):
        await live.invoke(sid, "escalate_to_supervisor", {"reason": "MANUAL_REQUEST"}, call_id="r1")


async def test_typed_failures_leave_clear_honest_reply(live, monkeypatch):
    async def unavailable(self, name, args, sid):
        raise ToolError("Configured service is unavailable.")
    monkeypatch.setattr("backend.service.ToolHub.execute", unavailable)
    sid = (await live.create(live=True))["id"]
    doc = await live.message(sid, "Mera AC cooling nahi kar raha, kal subah 10 baje technician bhej do")
    assert doc["transcript"][-1]["text"] == "An appointment has not been verified."
    assert doc["actions"][0]["payload"]["result"]["status"] == "error"
    assert not {"calendar", "gmail", "sheets"} & (await live.store.provider_proofs()).keys()
