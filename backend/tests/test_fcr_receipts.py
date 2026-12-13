import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from fastapi import FastAPI
import httpx
import pytest

from backend import fcr_receipts as jobs
from backend.customer_auth import signed
from backend.service import Desk
from backend.storage import MemoryStore


@pytest.fixture
async def fixed(monkeypatch):
    monkeypatch.setenv("VYLKOR_FCR_TASK_QUEUE", "test-receipts")
    store = MemoryStore()
    profile = {"uid": "customer", "email": "tester@example.invalid", "name": "Test Customer"}
    sid = (await Desk(store).create(customer_profile=profile))["id"]
    ref = "VKT-EXAMPLE"
    case = {"sessionId": sid, "reason": "SERVICE_COMPLETE", "reference": ref, "createdAt": datetime.now(UTC).isoformat(),
            "dispatches": [
                {"name": "zendesk", "reason": "SERVICE_COMPLETE", "success": True, "data": {"routingVerified": True}},
                {"name": "customer_email", "reason": "SERVICE_COMPLETE", "success": True,
                 "data": {"delivery": "accepted-by-gmail", "messageId": "accepted-id", "marker": "receipt-marker"}}]}
    await store.update(sid, lambda d: d.update(_fixed=True, _closingCase=case, finalConfirmation={
        "status": "accepted", "reference": ref, "messageId": "accepted-id"}))
    return store, sid


async def test_named_task_retries_after_transient_enqueue_failure(fixed, monkeypatch):
    store, sid = fixed
    sender = AsyncMock(side_effect=[httpx.ConnectError("network"), None])
    monkeypatch.setattr(jobs, "enqueue", sender)
    for expected in ("enqueue_pending", "queued", "queued"):
        await jobs.ensure_queued(store, await store.get(sid))
        assert (await store.get(sid))["_fcrReceipt"]["state"] == expected
    assert sender.await_count == 2
    assert sender.await_args_list[0] == sender.await_args_list[1]
    for flag in (False, None):
        await store.update(sid, lambda d: d.update(_fixed=flag, _fcrReceipt={}))
        await jobs.ensure_queued(store, await store.get(sid))
    assert sender.await_count == 2


async def test_task_accepts_provider_idempotency_and_has_no_customer_fields(fixed, monkeypatch):
    _, sid = fixed
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "project-abc")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://demo.example.invalid")
    monkeypatch.setattr(jobs, "adc_token", lambda: "cloud-access")
    requests = []
    client_type = httpx.AsyncClient
    def transport(req):
        task = json.loads(req.content)["task"]
        requests.append(task)
        assert req.headers["Authorization"] == "Bearer cloud-access"
        return (httpx.Response(200, json={"name": task["name"]}) if len(requests) == 1 else
                httpx.Response(409, json={"error": {"status": "ALREADY_EXISTS"}}))
    monkeypatch.setattr(jobs.httpx, "AsyncClient", lambda **kwargs: client_type(transport=httpx.MockTransport(transport), **kwargs))
    for _ in range(2):
        await jobs.enqueue(sid, "test-receipts")
    assert requests[0]["name"] == requests[1]["name"]
    delivery = requests[0]["httpRequest"]
    assert delivery["url"] == "https://demo.example.invalid/internal/fcr-receipts"
    assert jobs.opened(jobs.PURPOSE, delivery["headers"]["Authorization"][7:]) == sid
    assert "body" not in delivery and "tester@" not in str(requests)


async def test_worker_checks_proofs_and_acknowledges_once(fixed, monkeypatch):
    store, sid = fixed
    check = AsyncMock(side_effect=[{"state": "waiting_for_support_copy"}, {"state": "solved"}])
    monkeypatch.setattr(jobs, "Zendesk", lambda _: type("Adapter", (), {"reconcile_first_contact": check})())
    app = FastAPI()
    app.include_router(jobs.receipt_router(store))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://local") as client:
        assert (await client.post(jobs.PATH)).status_code == 403
        token = signed("session", sid, 300)
        assert (await client.post(jobs.PATH, headers={"Authorization": "Bearer " + token})).status_code == 403
        token = signed(jobs.PURPOSE, sid, 300)
        headers = {"Authorization": "Bearer " + token}
        for status in (503, 204, 204):
            assert (await client.post(jobs.PATH, headers=headers)).status_code == status
    assert check.await_count == 2
    assert check.await_args.args[1:] == ("tester@example.invalid", "VKT-EXAMPLE", {
        "delivery": "accepted-by-gmail", "messageId": "accepted-id", "marker": "receipt-marker"})
    assert (await store.get(sid))["_fcrReceipt"]["state"] == "solved"


async def test_worker_requires_verified_delivery_and_expires_cleanly(fixed, monkeypatch):
    store, sid = fixed
    check = AsyncMock()
    monkeypatch.setattr(jobs, "Zendesk", lambda _: type("Adapter", (), {"reconcile_first_contact": check})())
    await store.update(sid, lambda d: d["finalConfirmation"].update(messageId="another-receipt"))
    assert await jobs.reconcile(store, sid) == "waiting_for_support_copy"
    await store.update(sid, lambda d: d["_closingCase"].update(createdAt=(datetime.now(UTC)-timedelta(hours=25)).isoformat()))
    assert await jobs.reconcile(store, sid) == "review_required"
    assert check.await_count == 0


async def test_status_lookup_recovers_enqueue_after_outage(fixed, monkeypatch):
    store, sid = fixed
    store.name = "firestore"
    source = await store.get(sid)
    ticket_id = "VKT-EXAMPLE"
    store.resources[("tickets", ticket_id)] = {
        "ticketId": ticket_id, "customerUid": source["customerUid"], "sessionId": sid, "state": "resolved"}
    sender = AsyncMock()
    monkeypatch.setattr(jobs, "enqueue", sender)
    resolved = await Desk(store)._ticket_status({"ticket_id": ticket_id}, source)
    assert resolved["found"] and resolved["records"][0]["status"] == "resolved"
    assert sender.await_args.args == (sid, "test-receipts")
    assert (await store.get(sid))["_fcrReceipt"]["state"] == "queued"


async def test_phone_resolution_rechecks_provider_after_support_audit_before_marking_solved(fixed, monkeypatch):
    store, sid = fixed
    def phone_fixture(row):
        row["sourceChannel"] = "google-cx"
        next(item for item in row["_closingCase"]["dispatches"] if item["name"]=="zendesk")["data"]["zendeskTicketId"] = "42"
    await store.update(sid, phone_fixture)
    check = AsyncMock(return_value={"state":"solved"})
    readback = AsyncMock(side_effect=[{"id":"42", "status":"open"}, {"id":"42", "status":"solved"}])
    requester = AsyncMock()
    adapter = type("TelephoneReceiptAdapter", (), {"reconcile_first_contact":check, "_ticket":readback, "_verify_requester":requester})()
    monkeypatch.setattr(jobs,"Zendesk",lambda _:adapter)
    assert await jobs.reconcile(store,sid) == "waiting_for_support_copy"
    assert (await store.get(sid))["_fcrReceipt"]["state"] != "solved"
    assert await jobs.reconcile(store,sid) == "solved"
    assert await jobs.reconcile(store,sid) == "solved"
    assert check.await_count == readback.await_count == requester.await_count == 2
