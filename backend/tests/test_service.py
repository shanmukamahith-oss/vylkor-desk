import asyncio

import pytest

from backend.guardrails import evaluate
from backend.service import Desk, DeskError
from backend.storage import MemoryStore


@pytest.mark.parametrize(("phrase", "risk"), [
    ("Please refund ₹4,500", False), ("claim 5000 rupees", False),
    ("I want a refund of ₹5,500", True), ("refund ₹5,000.50 please", True),
    ("refund 6.5k please", True), ("₹६५०० रिफंड चाहिए", True),
    ("refund five thousand five hundred rupees", True),
    ("The refrigerator is smoking", True), ("The plug just started smoking", True),
    ("I stopped smoking yesterday", False), ("AC model 6700 isn't cooling", False), ("gas leak from the unit", True),
    ("wire se chingari aa rahi hai", True), ("there is a burning smell", True),
])
def test_policy(phrase, risk):
    assert bool(evaluate([phrase])) is risk


async def test_continuous_policy_and_takeover():
    desk = Desk(MemoryStore())
    s = await desk.create()
    sid = s["id"]
    assert await desk.authorize(sid, s["accessToken"])
    assert not await desk.authorize(sid, "wrong")
    await desk.input_text(sid, "I am angry", turn_id="a")
    assert (await desk.input_text(sid, "I am very angry", turn_id="a"))["status"] == "active"
    assert (await desk.input_text(sid, "I am furious", turn_id="b"))["status"] == "active"
    assert (await desk.input_text(sid, "Let me speak to a supervisor.", turn_id="c"))["status"] == "escalated"
    assert (await desk.takeover(sid))["status"] == "supervisor"
    with pytest.raises(DeskError):
        await desk.invoke(sid, "soft_reset_appliance", {"appliance": "AC"})
    assert [line["speaker"] for line in (await desk.get(sid))["transcript"]] == ["caller", "caller", "caller"]


async def test_direct_tool_cannot_bypass_policy():
    desk = Desk(MemoryStore())
    sid = (await desk.create())["id"]
    await desk.input_text(sid, "There is smoke coming from the appliance")
    with pytest.raises(DeskError):
        await desk.invoke(sid, "book_dispatch", {"ticketId": "VKT-1234"})
    assert all(a["tool"]=="escalate_to_supervisor" for a in (await desk.get(sid))["actions"])


@pytest.mark.parametrize("text", ["No, don't ask a senior technician to contact me. Just book tomorrow at ten.",
    "లేదు, లేదు. నాకు ఏ సీనియర్ టెక్నీషియన్‌ని సంప్రదించమని అడగొద్దు. నాకు రేపు పొద్దున 10:00 కి బుక్ చెయ్.",
    "No smoke or sparks. I just want the fan fixed.", "I'm furious that the booking failed again."])
async def test_model_escalation_cannot_invent_permission_or_risk(text):
    desk = Desk(MemoryStore())
    sid = (await desk.create())["id"]
    state = await desk.input_text(sid, text)
    assert not state["escalation"]
    for reason in ("MANUAL_REQUEST", "CUSTOMER_ANGER", "SAFETY_HAZARD", "HIGH_VALUE_REFUND"):
        with pytest.raises(DeskError, match="did not request"):
            await desk.invoke(sid, "escalate_to_supervisor", {"reason":reason})
    assert not (await desk.get(sid))["escalation"]


@pytest.mark.parametrize(("text", "expected"), [
    ("Don't ask a senior technician to call. The refrigerator is smoking.", "SAFETY_HAZARD"),
    ("Don't contact a supervisor. I want a refund of ₹5,001.", "HIGH_VALUE_REFUND"),
])
async def test_current_applicable_safety_or_refund_rule_takes_precedence(text, expected):
    desk = Desk(MemoryStore())
    sid = (await desk.create())["id"]
    assert (await desk.input_text(sid, text))["escalation"]["reason"] == expected
