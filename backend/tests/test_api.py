from fastapi.testclient import TestClient
import pytest

from backend.main import create_app
from backend.storage import MemoryStore


@pytest.fixture
def client():
    with TestClient(create_app(MemoryStore(), demo_delay=0)) as client:
        yield client


def test_session_capabilities_and_metrics(client):
    assert client.get("/api/health").json()["storage"] == "memory"
    first = client.post("/api/sessions", json={}).json()
    path = "/api/sessions/" + first["id"]
    assert client.get(path).status_code == 200
    client.cookies.clear()
    assert client.get(path).status_code == 404
    assert client.post(path + "/takeover", json={}).status_code == 404
    headers = {"X-Session-Token": first["accessToken"]}
    assert client.get(path, headers=headers).json()["metrics"]["calls"] == 0
    assert client.post("/api/sessions", json={"dialect": "invalid"}).status_code == 422
    assert client.post(path + "/message", headers=headers, json={"text": "AC warranty please"}).json()["actions"][0]["tool"] == "get_warranty"
    result = client.post(path + "/message", headers=headers, json={"text": "I want a refund of ₹5500"}).json()
    assert result["status"] == "escalated"
    assert client.post(path + "/takeover", headers=headers).json()["status"] == "supervisor"
    assert '"status":"supervisor"' in client.get(path + "/events", headers=headers).text


def test_deck_export_and_live_guard(client, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "test")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.delenv("VYLKOR_LIVE_ACCESS_KEY", raising=False)
    assert client.post("/api/sessions", json={"live": True}).status_code == 403
    monkeypatch.setenv("VYLKOR_LIVE_ACCESS_KEY", "test-operator")
    assert client.post("/api/sessions", json={"live": True}, headers={"X-Live-Key": "wrong"}).status_code == 403
    assert client.post("/api/sessions", json={"live": True}, headers={"X-Live-Key": "test-operator"}).status_code == 201
    call = client.post("/api/sessions", json={}).json()
    path = f"/api/sessions/{call['id']}/slides"
    headers = {"X-Session-Token": call["accessToken"]}
    assert client.get(path, headers=headers).json()["slides"]
    doc = client.get(path+"/export", headers=headers)
    assert "attachment" in doc.headers["Content-Disposition"]
    assert "<section>" in doc.text


def test_sandbox_decision_reuses_persisted_reset_and_ticket_ownership():
    import asyncio
    from backend.service import Desk, DeskError
    async def run():
        desk = Desk(MemoryStore())
        sid = (await desk.create())["id"]
        args = {"appliance": "AC"}
        assert (await desk.invoke(sid, "check_appliance_sensors", args))["sensors"]["fault"]
        await desk.invoke(sid, "soft_reset_appliance", args)
        assert (await desk.invoke(sid, "check_appliance_sensors", args))["sensors"]["fault"] is None
        with pytest.raises(DeskError):
            await desk.invoke(sid, "update_ticket", {"ticketId":"external", "note":"test"})
    asyncio.run(run())
