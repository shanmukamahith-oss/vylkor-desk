import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from vylkor_mcp import TOOLS, ToolError, ToolHub
from vylkor_mcp.common import IST

S = "independent-session"


@pytest.mark.asyncio
async def test_sandbox_journey_keeps_cross_tool_references():
    hub = ToolHub()
    async def call(name, **args):
        result = await hub.execute(name, args, S)
        assert result["mode"] == "sandbox"
        assert result["provider"] == TOOLS[name]["provider"]
        assert len(result["receiptId"]) == 20
        return result
    before = await call("check_appliance_sensors", appliance="AC")
    reset = await call("soft_reset_appliance", appliance="AC")
    after = await call("check_appliance_sensors", appliance="AC")
    assert before["sensors"]["fault"] and reset["resetVerified"] and after["sensors"]["fault"] is None
    ticket = (await call("create_ticket", appliance="AC", issue="Room is warm"))["ticketId"]
    note = await call("update_ticket", ticketId=ticket, note="Needs technician")
    assert note["private"] and note["ticketId"] == ticket
    booking = await call("book_dispatch", ticketId=ticket)
    slot = datetime.fromisoformat(booking["slot"]).astimezone(IST)
    assert slot.date() == datetime.now(IST).date() + timedelta(days=1) and slot.hour == 10
    row = await call("append_ledger", customer="Demo", appliance="AC", ticketId=ticket, slot=booking["slot"], cost=0)
    receipt = await call("send_receipt", ticketId=ticket, slot=booking["slot"])
    assert row["row"][2:4] == [ticket, receipt["slot"]]
    assert receipt["recipient"].endswith(".invalid")
    document = await call("create_service_document", ticketId=ticket, summary="Dispatch booked.")
    assert document["body"] == "Dispatch booked."
    deck = await call("generate_slides", metrics={"calls": 4, "completed": 3, "firstContactFixPct": 50, "avgLatencyMs": None})
    assert any("50%" in bullet for slide in deck["slides"] for bullet in slide["bullets"])
    assert await call("create_ticket", appliance="AC", issue="Room is warm") == await call("create_ticket", appliance="AC", issue="Room is warm")
    with pytest.raises(ToolError, match="does not belong"):
        await hub.execute("update_ticket", {"ticketId": ticket, "note": "Different session"}, "other")


@pytest.mark.parametrize("appliance", ["AC", "refrigerator", "washing machine"])
@pytest.mark.parametrize("tool,kind", [("search_sop", "sop"), ("get_warranty", "warranty")])
async def test_grounding_filters_appliance_and_document_kind(appliance, tool, kind):
    receipt = await ToolHub().execute(tool, {"appliance": appliance}, S)
    assert receipt["kind"] == kind and receipt["appliance"] == appliance
    assert receipt["sourceMode"] == "illustrative-prototype-policy"
    assert receipt["sources"][0]["id"] and receipt["sources"][0]["excerpt"]


@pytest.mark.parametrize("name,args", [
    ("check_appliance_sensors", {"appliance": "dryer"}), ("book_dispatch", {}),
    ("book_dispatch", {"ticketId": "123", "slot": "2027-11-01T10:00:00"}),
    ("create_ticket", {"appliance": "AC", "issue": "test", "destination": "untrusted"}),
    ("generate_slides", {"metrics": {"calls": 1, "completed": 2}}),
    ("generate_slides", {"metrics": {"calls": 1, "completed": 1, "avgLatencyMs": float("nan")}})])
async def test_invalid_arguments_rejected(name, args):
    with pytest.raises(ToolError):
        await ToolHub().execute(name, args, S)


async def test_live_missing_credentials_never_uses_fixture(monkeypatch):
    monkeypatch.delenv("HOME_BRIDGE_URL", raising=False)
    with pytest.raises(ToolError, match="HOME_BRIDGE_URL"):
        await ToolHub(live=True).execute("check_appliance_sensors", {"appliance": "AC"}, S)


async def test_stdio_client_discovers_and_calls_tools():
    root = Path(__file__).resolve().parents[2]
    params = StdioServerParameters(command=sys.executable, args=["-m", "vylkor_mcp"], cwd=root,
                                  env={"PYTHONPATH": str(root / "mcp-servers"), "VYLKOR_STORAGE": "memory"})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        assert (await session.initialize()).serverInfo.name == "vylkor-desk-actions"
        assert {t.name for t in (await session.list_tools()).tools} == TOOLS.keys()
        response = await session.call_tool("get_warranty", {"appliance": "AC"})
        assert not response.isError and response.structuredContent["mode"] == "sandbox"
        invalid = await session.call_tool("check_appliance_sensors", {"appliance": "unknown"})
        assert invalid.isError


async def test_local_drive_export_in_live_mode(tmp_path, monkeypatch):
    items = [{"id": "d1#1", "title": "Washer coverage", "text": "Use the verified invoice.",
              "kind": "warranty", "appliance": "washing machine", "url": "https://docs.google.com/document/d/d1/edit"}]
    (tmp_path / "export.json").write_text(json.dumps(items))
    (tmp_path / "._export.json").write_bytes(b"macOS file metadata")
    monkeypatch.setenv("VYLKOR_SOP_DIR", str(tmp_path))
    for name in ("GOOGLE_DRIVE_SOP_FOLDER_ID", "VERTEX_SEARCH_DATA_STORE_ID"):
        monkeypatch.delenv(name, raising=False)
    result = await ToolHub(live=True).execute("get_warranty", {"appliance": "washing machine"}, S)
    assert result["sourceMode"] == "local-export" and result["sources"][0]["id"] == "d1#1"
    (tmp_path / "new-export.json").write_text("{not valid}")
    with pytest.raises(ToolError, match="unreadable catalog"):
        await ToolHub(live=True).execute("get_warranty", {"appliance": "washing machine"}, S)


@pytest.mark.parametrize("unsafe", [True, False])
async def test_home_bridge_requires_completion_readback(unsafe, monkeypatch):
    monkeypatch.setenv("HOME_BRIDGE_URL", "https://bridge.example.invalid")
    monkeypatch.setenv("HOME_BRIDGE_TOKEN", "fixture")
    monkeypatch.setenv("HOME_DEVICE_MAP", '{"AC":"unit-1"}')
    requests = []
    def provider(req):
        requests.append(req.method)
        if req.method == "POST":
            return httpx.Response(200, json={"operationId": "op"})
        return httpx.Response(200, json={"deviceId": "unit-1", "sensors": {"compressor": "running"},
            "hazard": unsafe, "resetAllowed": True, "resetState": "pending", "lastResetOperationId": "older"})
    hub = ToolHub(True, transport=httpx.MockTransport(provider))
    with pytest.raises(ToolError, match="safe|reconciliation"):
        await hub.execute("soft_reset_appliance", {"appliance": "AC"}, S)
    assert requests == (["GET"] if unsafe else ["GET", "POST", "GET"])
