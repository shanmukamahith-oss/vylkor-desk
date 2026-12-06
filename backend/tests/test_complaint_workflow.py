from collections import Counter

import pytest

from backend.service import Desk, DeskError
from backend.storage import MemoryStore
from vylkor_mcp.schema import COMPLAINT_STEPS


class StoredCases(MemoryStore):
    name = "firestore"


async def test_complaint_has_one_firestored_case_and_one_set_of_confirmations(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    monkeypatch.setattr("backend.service.zendesk_enabled", lambda: True)
    desk = Desk(StoredCases())
    sid = (await desk.create(customer_profile={"uid": "customer-test", "email": "qa@example.invalid"}))["id"]
    counts = Counter()
    original = desk._run_provider

    async def run(sid, name, args, doc):
        counts[name] += 1
        if name not in COMPLAINT_STEPS:
            return await original(sid, name, args, doc)
        if name == "sync_zendesk_complaint":
            assert all(desk._complaint_links(args, doc)[k] for k in ("documentUrl", "ledgerUrl"))
        return {"name": name, "success": True, "status": "success", "externalId": name,
                "proofUrl": "https://example.invalid/" + name, "timestamp": "now",
                "zendeskTicketId": "123", "customerUrl": "https://example.invalid/case/123"}

    monkeypatch.setattr(desk, "_run_provider", run)
    await desk.message(sid, "My AC is not cooling.")
    await desk.message(sid, "Please file a complaint.")
    result = await desk.invoke(sid, "create_ticket", {"appliance": "AC", "issue": "AC is not cooling."}, "repeat")
    assert result["success"] and result["zendeskTicketId"] == "123"
    assert counts == Counter(dict.fromkeys(["create_ticket", *COMPLAINT_STEPS], 1))
    state = await desk.store.get(sid)
    assert (await desk.store.read_customer_records("customer-test"))[0]["ticketId"] == result["ticketId"]
    assert not any(a["tool"] == "book_dispatch" for a in state["actions"])
    with pytest.raises(DeskError, match="inside a registered complaint"):
        await desk.invoke(sid, "send_complaint_receipt", {"ticketId": result["ticketId"], "appliance": "AC", "issue": "x"})
