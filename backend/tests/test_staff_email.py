"""Written staff updates use the ticket owner's verified mailbox and survive retried requests."""
import asyncio
from unittest.mock import AsyncMock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from backend import customer_auth, field_mail, field_ops, staff_updates, supervisor
from backend.call_outcomes import service_ticket_id
from backend.operations import attach_escalation
from backend.service import Desk
from backend.storage import MemoryStore, now
from vylkor_mcp.common import public_ref
from vylkor_mcp.http import ProviderHTTPError


@pytest.fixture
def case(monkeypatch):
    monkeypatch.delenv("VYLKOR_FCR_TASK_QUEUE", raising=False)
    monkeypatch.setenv("ZENDESK_SUBDOMAIN", "hcltechnologies-17985")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://desk.example.invalid")
    desk = Desk(MemoryStore())
    customer = {"uid": "owner-of-this-ticket", "email": "actual-caller@example.invalid", "name": "Caller"}
    sid = asyncio.run(desk.create(customer_profile=customer))["id"]
    doc = asyncio.run(desk.store.update(sid, lambda row: attach_escalation(row, "MANUAL_REQUEST")))
    ref = doc["escalation"]["reference"]
    ticket = service_ticket_id(sid, doc["escalation"])
    return desk, customer, sid, ref, ticket


def test_staff_roles_send_exact_customer_email_history_and_replay(case, monkeypatch):
    desk, customer, sid, ref, ticket = case
    staff = {"uid": "staff", "email": "operator@example.invalid", "role": "supervisor"}
    async def who(*args, **kwargs):
        return staff
    for module in (supervisor, customer_auth, field_ops):
        monkeypatch.setattr(module, "identity_from_connection", who)
    accepted = []
    async def send(gateway, message):
        accepted.append(message)
        return {"messageId": f"gmail-{len(accepted)}"}
    monkeypatch.setattr(field_mail, "send_message", send)
    app = FastAPI()
    app.include_router(supervisor.supervisor_router(desk))
    app.include_router(field_ops.ops_router(desk))
    app.include_router(customer_auth.auth_router(desk.store))
    path = f"/api/supervisor/escalations/{ref}"
    text = "  Check <panel> & latch.\n  Precisely as written.  "
    with TestClient(app) as client:
        assert client.post(path + "/takeover").status_code == 200
        body = {"text": text, "requestId": "stable-reply"}
        for _ in range(2):
            result = client.post(path + "/message", json=body)
            assert result.status_code == 200
            assert result.json()["updates"][0]["message"] == text
        assert client.post(path + "/message", json={**body, "text": "conflicting"}).status_code == 409
        visit = public_ref(sid)
        desk.store.resources["bookings", visit] = {"reference": visit, "ticketId": ticket, "customerUid": customer["uid"],
            "sessionId": sid, "technicianEmail": "tech@example.invalid", "jobStatus": "Assigned", "updatedAt": now()}
        staff.update(role="technician")
        tech = f"/api/technician/jobs/{visit}"
        assert client.post(tech + "/message", json=body).status_code == 404
        staff.update(email="tech@example.invalid")
        for _ in range(2):
            assert client.post(tech + "/message", json={"text": "Inspect the gasket.", "requestId": "tech-note"}).status_code == 200
        for _ in range(2):
            assert client.post(tech + "/status", json={"status": "En Route"}).status_code == 200
        assert client.post(tech + "/message", json={"text":"Inspect the gasket.", "requestId":"tech-note"}).json()["status"] == "Assigned"
        assert len(accepted) == 4
        assert len({msg["Message-ID"] for msg in accepted}) == 4
        for msg in accepted:
            assert str(msg["To"]) == customer["email"]
            assert [addr.addr_spec for addr in msg["Cc"].addresses] == ["shanmukamahith@gmail.com", "support@hcltechnologies-17985.zendesk.com"]
            assert ticket in msg.get_body(preferencelist=("plain",)).get_content()
        assert text in accepted[1].get_body(preferencelist=("plain",)).get_content()
        assert "&lt;panel&gt; &amp; latch" in accepted[1].get_body(preferencelist=("html",)).get_content()
        assert "Status: En Route" in accepted[-1].get_body(preferencelist=("plain",)).get_content()
        assert all(line["text"] != text for line in asyncio.run(desk.store.get(sid))["transcript"])
        staff.update(**customer, role="customer")
        updates = client.get("/api/me/tickets").json()["tickets"][0]["staffUpdates"]
        assert {u["message"] for u in updates} == {text, "Inspect the gasket.", "Visit status changed to En Route.", "Your service team accepted this case for email follow-up."}
        assert all(u["emailStatus"] == "accepted" and u["ticketId"] == ticket for u in updates)
        staff.update(uid="unrelated")
        assert client.get("/api/me/tickets").json()["tickets"] == []
        assert client.post(path + "/message", json=body).status_code == 403


@pytest.mark.parametrize("failure,expected", [(ProviderHTTPError(429), "retry"), (TimeoutError(), "review")])
async def test_staff_mail_ack_failure_and_task_retry(case, failure, expected, monkeypatch):
    desk, customer, sid, ref, ticket = case
    doc = await desk.store.get(sid)
    queue = AsyncMock()
    send = AsyncMock(side_effect=[failure, {"messageId": "ack"}])
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "receipts")
    monkeypatch.setattr(staff_updates, "enqueue", queue)
    monkeypatch.setattr(field_mail, "send", send)
    with pytest.raises(HTTPException):
        await staff_updates.case_update(desk.store, doc, "Accepted", "Please check the panel.", "unique")
    docid = queue.await_args.args[0]
    assert queue.await_args.kwargs["staff_email"]
    assert desk.store.resources[staff_updates.COLLECTION, docid]["_effects"]["email"]["state"] == expected
    if expected == "retry":
        assert (await staff_updates.send_pending(desk.store, docid))["emailStatus"] == "accepted"
        assert (await staff_updates.send_pending(desk.store, docid))["emailStatus"] == "accepted"
        assert send.await_count == 2
    else:
        with pytest.raises(HTTPException):
            await staff_updates.send_pending(desk.store, docid)
        assert send.await_count == 1


async def test_unverified_or_mismatched_ticket_owner_blocks_delivery(case, monkeypatch):
    desk, customer, sid, ref, ticket = case
    doc = await desk.store.get(sid)
    send = AsyncMock()
    monkeypatch.setattr(field_mail, "send", send)
    desk.store.resources["tickets", ticket] = {"ticketId":ticket, "sessionId": sid, "customerUid":"other"}
    for profile in (doc, {**doc, "customerUid": ""}):
        with pytest.raises(HTTPException):
            await staff_updates.case_update(desk.store, profile, "Updated", "Private", "one")
    send.assert_not_awaited()
    assert not await staff_updates.history(desk.store, customer["uid"])


async def test_unverified_zendesk_thread_uses_local_ticket_and_verified_customer(case, monkeypatch):
    from vylkor_mcp import zendesk
    from vylkor_mcp.common import ToolError
    desk, customer, sid, ref, ticket = case
    doc = await desk.store.get(sid)
    desk.store.resources["tickets", ticket] = {"ticketId":ticket, "sessionId":sid, "customerUid":customer["uid"],
        "zendeskTicketId":"99999", "zendeskExternalId":"unconfirmed", "zendeskTenant":"hcltechnologies-17985"}
    monkeypatch.setattr(zendesk, "enabled", lambda: True)
    monkeypatch.setattr(zendesk.Zendesk, "mail_thread", AsyncMock(side_effect=ToolError("Requester differs.")))
    send = AsyncMock(return_value={"messageId":"accepted"})
    monkeypatch.setattr(field_mail, "send_message", send)
    await staff_updates.case_update(desk.store, doc, "In review", "The repair is scheduled.", "note")
    message = send.await_args.args[1]
    assert message["To"] == customer["email"] and not message["X-Vylkor-Zendesk-Ticket"]
    assert ticket in message["Subject"] and "99999" not in message.as_string()
