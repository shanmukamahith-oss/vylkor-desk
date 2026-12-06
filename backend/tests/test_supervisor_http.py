from fastapi.testclient import TestClient

from backend.main import create_app
from backend.storage import MemoryStore


def test_scoped_handoff_and_team_routing(monkeypatch):
    monkeypatch.setenv("VYLKOR_OPERATOR_SECRET", "fixture-only-team-key")
    with TestClient(create_app(MemoryStore())) as client:
        a, b = [client.post("/api/sessions", json={}).json() for _ in range(2)]
        owner = {"X-Session-Id": a["id"], "X-Session-Token": a["accessToken"]}
        other = {"X-Session-Id": b["id"], "X-Session-Token": b["accessToken"]}
        team = {"X-Live-Key": "fixture-only-team-key"}
        base = "/api/supervisor"
        assert client.get(base+"/inbox").status_code == 403
        assert client.get(base+"/inbox", headers=owner).json() == {"items": []}
        result = client.post("/api/sessions/"+a["id"]+"/message", json={"text": "I need a refund of ₹6500"}, headers=owner).json()
        ref = result["escalation"]["reference"]
        detail = base+"/escalations/"+ref
        assert client.get(base+"/inbox", headers=other).json() == {"items": []}
        assert client.post(detail+"/takeover", headers=other).status_code == 404
        assert client.get(base+"/inbox", headers=team).json()["items"][0]["ref"] == ref
        session = client.get(detail, headers=team).json()["session"]
        assert not any(key.startswith("_") or key == "accessToken" for key in session)
        assert client.post(detail+"/takeover", headers=owner).json()["item"]["status"] == "taken"
        assert client.post(detail+"/message", json={"text": "I have your handoff."}, headers=team).json()["session"]["transcript"][-1]["speaker"] == "supervisor"
        assert client.post(detail+"/resolve", headers=team).json()["item"]["status"] == "resolved"


def test_public_status_rejects_unavailable_live_judge(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    with TestClient(create_app(MemoryStore())) as client:
        report = client.get("/api/connectors").json()
        assert report["judgeLive"] is False
        assert not any(row["status"] == "verified" for row in report["connectors"])
        assert client.post("/api/sessions", json={"live": True, "judge": True}).status_code == 503
