import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.service import Desk
from backend.storage import MemoryStore
from backend.supervisor import supervisor_router


@pytest.mark.parametrize("operator", [True, False])
def test_supervisor_role_and_case_takeover(monkeypatch,operator):
    import asyncio
    from unittest.mock import AsyncMock
    mail = AsyncMock(return_value={"messageId":"gmail-accepted"})
    monkeypatch.setattr("backend.field_mail.send", mail)
    for key in ("GOOGLE_SHEET_ID","GOOGLE_SLIDES_ID","GOOGLE_PROOF_FOLDER_ID"):
        monkeypatch.setenv(key,"fixture")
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
        detail=client.post(base+"/message",json={"text":"I have your handoff."}).json()
        assert detail["updates"][0]["message"]=="I have your handoff." and detail["updates"][0]["emailStatus"]=="accepted"
        assert all(line["speaker"]!="supervisor" for line in detail["session"]["transcript"])
        resolved=client.post(base+"/resolve").json()
        assert resolved["item"]["status"]=="resolved" and resolved["updates"][0]["status"]=="Resolved"
        assert mail.await_count==3 and all(call.args[0]=="customer@example.com" for call in mail.await_args_list)


def test_booking_ticket_links_are_supervisor_only_tenant_scoped_and_pageable(monkeypatch):
    store = MemoryStore()
    linked = {"zendeskTenant": "desk-fixture", "zendeskExternalId": "provider-receipt",
              "customerUid": "private-customer"}
    for index in range(1, 27):
        store.resources["tickets", f"VKT-{index:014X}"] = {**linked, "zendeskTicketId": str(index)}
    store.resources["tickets", "VKT-0000000000001B"] = {**linked, "zendeskTicketId": "99", "zendeskTenant": "other"}
    store.resources["tickets", "VKT-0000000000001C"] = {**linked, "zendeskTicketId": "not-a-number"}

    async def customer(*args):
        return {"uid": "fixture"}

    monkeypatch.setenv("ZENDESK_SUBDOMAIN", "desk-fixture")
    monkeypatch.setattr("backend.supervisor.identity_from_connection", customer)
    monkeypatch.setattr("backend.supervisor.is_supervisor", lambda _: False)
    app = FastAPI()
    app.include_router(supervisor_router(Desk(store)))
    path = "/api/supervisor/zendesk-tickets"
    with TestClient(app) as client:
        assert client.get(path).status_code == 403
        monkeypatch.setattr("backend.supervisor.is_supervisor", lambda _: True)
        first = client.get(path).json()
        assert len(first["tickets"]) == 25
        second = client.get(path, params={"after": first["nextCursor"]}).json()
        assert second == {"tickets": [{"externalId": "ZD-26", "proofUrl":
                                       "https://desk-fixture.zendesk.com/agent/tickets/26"}], "nextCursor": None}
        assert client.get(path, params={"after": "../other"}).status_code == 422
