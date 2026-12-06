import asyncio
import shutil

import pytest

from backend.guardrails import evaluate
from backend.service import Desk, DeskError
from backend.storage import MemoryStore


@pytest.mark.parametrize(("phrase", "risk"), [
    ("Please refund ₹4,500", False), ("claim 5000 rupees", False),
    ("I want a refund of ₹5,500", True), ("refund ₹5,000.50 please", True),
    ("refund 6.5k please", True), ("₹६५०० रिफंड चाहिए", True),
    ("refund five thousand five hundred rupees", True),
    ("AC model 6700 isn't cooling", False), ("gas leak from the unit", True),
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
    assert (await desk.input_text(sid, "I am furious", turn_id="b"))["status"] == "escalated"
    assert (await desk.takeover(sid))["status"] == "supervisor"
    with pytest.raises(DeskError):
        await desk.invoke(sid, "soft_reset_appliance", {"appliance": "AC"})
    assert len((await desk.get(sid))["transcript"]) == 3


async def test_golden_journey_and_replay_protection():
    desk = Desk(MemoryStore(), demo_delay=0)
    s = await desk.create()
    sid = s["id"]
    await desk.start_demo(sid, "golden")
    for _ in range(40):
        await asyncio.gather(desk.advance(sid), desk.advance(sid))
    done = await desk.get(sid)
    assert done["status"] == "completed"
    assert len(done["actions"]) == 8
    assert all(a["status"] not in {"Running", "Failed"} for a in done["actions"])
    assert all(a["mode"] == "sandbox" for a in done["actions"])
    assert done["interruptions"] == 1
    assert done["latencyMs"] is None
    assert done["metrics"]["firstContactFixPct"] == 0
    assert "accessToken" not in done
    assert (await desk.slides(sid))["slides"]
    with pytest.raises(DeskError):
        await desk.start_demo(sid, "golden")


async def test_hosted_golden_catalog_ignores_packaged_macos_metadata(tmp_path, monkeypatch):
    from vylkor_mcp import grounding
    shutil.copyfile(grounding.FIXTURES / "demo.json", tmp_path / "demo.json")
    (tmp_path / "._demo.json").write_bytes(b"\x00\x05\x16\x07macOS resource fork")
    monkeypatch.setattr(grounding, "FIXTURES", tmp_path)
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    monkeypatch.setenv("GOOGLE_DRIVE_SOP_FOLDER_ID", "hosted-policy-folder")
    monkeypatch.setenv("VYLKOR_SOP_DIR", str(tmp_path / "unused-live-export"))
    desk = Desk(MemoryStore(), demo_delay=0)
    sid = (await desk.create())["id"]
    await desk.start_demo(sid, "golden")
    for _ in range(24):
        state = await desk.advance(sid)
        if state["status"] != "active":
            break
    assert state["status"] == "completed" and len(state["actions"]) == 8
    assert all(a["mode"] == "sandbox" and a["success"] for a in state["actions"])
    warranty = next(a for a in state["actions"] if a["tool"] == "get_warranty")
    assert warranty["payload"]["result"]["sourceMode"] == "illustrative-prototype-policy"


async def test_direct_tool_cannot_bypass_policy():
    desk = Desk(MemoryStore())
    sid = (await desk.create())["id"]
    await desk.input_text(sid, "There is smoke coming from the appliance")
    with pytest.raises(DeskError):
        await desk.invoke(sid, "book_dispatch", {"ticketId": "ZD-1234"})
    assert not (await desk.get(sid))["actions"]
