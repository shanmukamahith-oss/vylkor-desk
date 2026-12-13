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
    for name in ["HOME_BRIDGE_URL"]:
        monkeypatch.delenv(name, raising=False)
    return Desk(StoreDouble())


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
        return {"externalId": channel + "42", "routingVerified": channel == "zendesk", "url": "https://docs.google.com/spreadsheets/d/s" if channel == "ledger" else None}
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
    assert sorted(seen) == ["document", "gmail", "ledger", "ticket", "zendesk"] and routed["escalation"]["routingStatus"] == "verified"
    assert routed["escalation"]["alertAccepted"] and first_ref == routed["escalation"]["reference"]
    again = await second.invoke(sid, "escalate_to_supervisor", {"reason": expected})
    assert again["success"] and again["externalId"] == first_ref and len(seen) == 5
    assert any(a["tool"] == "escalate_to_supervisor" and a["status"] == "Escalated" for a in routed["actions"])
    wait = await live.input_text(sid, "I am still here", turn_id="new")
    assert wait["status"] == "escalated"
    assert (await second.escalation_by_reference(first_ref))["revision"] == wait["revision"]
    taken = await second.takeover(sid)
    assert taken["escalation"]["status"] == "accepted"
    from fastapi import HTTPException
    with pytest.raises(HTTPException, match="verified email"):
        await live.supervisor_text(sid, "I am reviewing this.")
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
    assert "URGENT" in state["escalation"]["confirmation"]
    assert not state["priorityContact"]["alertAccepted"]
    await live.escalate(sid, callback=True)
    await live.escalate(sid, callback=True)
    assert calls == {"gmail": 1, "ledger": 1, "calendar": 1, "document": 1, "ticket": 1, "zendesk": 1}


async def test_thresholds_verified_before_typed_or_model_escalation(live, monkeypatch):
    async def accept(self, channel, doc):
        return {"externalId": channel + "-42", "routingVerified": channel == "zendesk"}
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
