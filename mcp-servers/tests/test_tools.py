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
    monkeypatch.setenv("HOME_DEVICE_MAP", '{"customer":{"AC":"unit-1"}}')
    requests = []
    def provider(req):
        requests.append(req.method)
        if req.method == "POST":
            return httpx.Response(200, json={"operationId": "op"})
        return httpx.Response(200, json={"deviceId": "unit-1", "sensors": {"compressor": "running"},
            "hazard": unsafe, "resetAllowed": True, "resetState": "pending", "lastResetOperationId": "older"})
    hub = ToolHub(transport=httpx.MockTransport(provider),context={"customerUid":"customer"})
    with pytest.raises(ToolError, match="safe|reconciliation"):
        await hub.execute("soft_reset_appliance", {"appliance": "AC"}, S)
    assert requests == (["GET"] if unsafe else ["GET", "POST", "GET"])
