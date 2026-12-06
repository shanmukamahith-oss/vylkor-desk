import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.service import Desk
from backend.storage import MemoryStore
from backend.supervisor import supervisor_router


@pytest.mark.parametrize("operator", [True, False])
def test_supervisor_role_and_case_takeover(monkeypatch,operator):
    import asyncio
    service=Desk(MemoryStore())
    state=asyncio.run(service.create(customer_profile={"uid":"customer","email":"customer@example.com"}))
    asyncio.run(service.input_text(state["id"],"I want a refund of ₹6500"))
    case=asyncio.run(service.get(state["id"]))["escalation"]
    async def who(*args):
        return {"uid":"staff","email":"owner@example.com" if operator else "customer@example.com"}
    monkeypatch.setattr("backend.supervisor.identity_from_connection",who)
    monkeypatch.setattr("backend.supervisor.is_supervisor",lambda user:user["email"]=="owner@example.com")
    app=FastAPI()
    app.include_router(supervisor_router(service))
    with TestClient(app) as client:
        inbox=client.get("/api/supervisor/inbox")
        base="/api/supervisor/escalations/"+case["reference"]
        if not operator:
            assert inbox.status_code==403 and client.post(base+"/takeover").status_code==403
            return
        assert inbox.json()["items"][0]["ref"]==case["reference"]
        assert client.post(base+"/takeover").json()["item"]["status"]=="taken"
        assert client.post(base+"/message",json={"text":"I have your handoff."}).json()["session"]["transcript"][-1]["speaker"]=="supervisor"
        assert client.post(base+"/resolve").json()["item"]["status"]=="resolved"
