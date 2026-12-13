import asyncio
from collections import Counter

import pytest

from backend.call_menu import selected_option
from backend.call_outcomes import upsert_service_ticket
from backend.service import Desk
from backend.storage import MemoryStore
from vylkor_mcp import ToolError


class StoreDouble(MemoryStore):
    name = "firestore"


PROFILE = {"uid": "arbitrary-judge-112", "email": "visiting.judge@example.invalid", "name": "Visiting Judge"}


@pytest.fixture
def workflow(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    monkeypatch.setattr("backend.service.zendesk_enabled", lambda: True)
    calls = Counter()
    async def notify(self, channel, doc):
        case = doc["escalation"]
        calls[(case["reason"], channel)] += 1
        await asyncio.sleep(0)
        if channel == "ticket":
            return await upsert_service_ticket(self.store, doc, case)
        if channel == "zendesk":
            return {"externalId": "ZD-82", "zendeskTicketId": "82", "zendeskExternalId": case["reference"],
                    "zendeskTenant": "controlled-tenant", "routingVerified": True}
        if channel == "customer_email":
            assert doc["customerUid"] == doc["customerProfile"]["uid"]
            assert doc["customerProfile"]["email"] == PROFILE["email"]
            assert {"ticket", "document", "zendesk", "ledger"} <= {r["name"] for r in case["dispatches"] if r.get("success")}
            return {"messageId": "accepted-controlled"}
        return {"externalId": channel + "-controlled"}
    monkeypatch.setattr(Desk, "_notify", notify)
    return Desk(StoreDouble()), calls


@pytest.mark.parametrize("refusal", ["do not forward me to a supervisor", "I don't want a specialist", "no supervisor please",
                                      "maybe five", "my ticket number is 5", "would a specialist help?"])
def test_ambiguous_words_do_not_consent_to_dial(refusal):
    assert not selected_option(refusal, offered=True)


async def test_specialist_selection_replays_and_closing_do_not_duplicate_delivery(workflow, monkeypatch):
    desk, calls = workflow
    test_number = "+" + "1202" + "5550198"
    monkeypatch.setenv("TECHNICAL_SPECIALIST_FORWARD_NUMBER", test_number)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.select_menu(sid, 1, appliance="AC")
    pending = await desk.input_text(sid, "talk to specialist", "voice-turn", final=False)
    assert not pending.get("forwarding")
    result = await desk.input_text(sid, "talk to specialist", "voice-turn", final=True)
    card = result["priorityContact"]
    assert "telUrl" not in card and card["queue"] == "Technical Specialist Priority Desk"
    assert card["priority"] == "urgent" and card["alertAccepted"] and card["customerAlertAccepted"]
    assert card["reference"].startswith("ESC-") and card["zendeskTicketId"] == "82"
    assert test_number not in str(await desk.store.get(sid))
    await desk.request_forward(sid, "specialist", turn_id="clicked-again")
    await asyncio.gather(desk.end_voice(sid), Desk(desk.store).end_voice(sid))
    assert calls[("TECHNICAL_SPECIALIST", "customer_email")] == calls[("TECHNICAL_SPECIALIST", "gmail")] == 1


async def test_safety_and_independent_specialist_route_both_stay_urgent(workflow):
    desk, calls = workflow
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    state = await desk.input_text(sid, "The AC is giving off smoke.")
    assert not state["handoffOffer"]["active"] and not state.get("forwarding")
    assert state["escalation"]["route"] == "Safety & Field Emergency Supervisor"
    await desk.request_forward(sid, "continue")
    after_decline = await desk.input_text(sid, "Thanks for recording that.")
    assert not after_decline["handoffOffer"]["active"]
    chosen = await desk.request_forward(sid, "specialist")
    assert chosen["priorityContact"]["queue"] == "Technical Specialist Priority Desk"
    assert chosen["specialistCase"]["reference"] != chosen["escalation"]["reference"]
    assert chosen["escalation"]["route"] == state["escalation"]["route"]
    await desk.end_voice(sid)
    assert calls[("TECHNICAL_SPECIALIST", "customer_email")] == 1 and calls[("SAFETY_HAZARD", "customer_email")] == 1
    assert calls[("TECHNICAL_SPECIALIST", "zendesk")] == calls[("SAFETY_HAZARD", "zendesk")] == 1


async def test_concurrent_end_creates_one_final_confirmation_only_for_verified_profile(workflow):
    desk, calls = workflow
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.input_text(sid, "Thank you for the information")
    await asyncio.gather(desk.end_voice(sid), Desk(desk.store).end_voice(sid))
    state = await desk.get(sid)
    assert state["finalConfirmation"]["status"] == "accepted" and state["finalConfirmation"]["reference"].startswith("VKT-")
    assert all(count == 1 for count in calls.values())
    anonymous = (await desk.create())["id"]
    await desk.input_text(anonymous, "Thanks")
    assert not (await desk.end_voice(anonymous)).get("finalConfirmation")
    assert all(count == 1 for count in calls.values())


async def test_uncertain_final_delivery_is_preserved_for_review(workflow, monkeypatch):
    desk, _ = workflow
    original = Desk._notify
    attempts = []
    async def interrupted(self, channel, doc):
        if channel == "customer_email":
            attempts.append(channel)
            raise ToolError("Gmail response timed out")
        return await original(self, channel, doc)
    monkeypatch.setattr(Desk, "_notify", interrupted)
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    await desk.input_text(sid, "Thanks")
    await desk.end_voice(sid)
    assert (await desk.end_voice(sid))["finalConfirmation"]["status"] == "review_needed"
    assert attempts == ["customer_email"]


async def test_late_phone_pairing_keeps_existing_ticket_and_only_sends_one_new_customer_confirmation(workflow, monkeypatch):
    desk, calls = workflow
    sid = (await desk.create())["id"]
    await desk.store.update(sid, lambda row: row.update(sourceChannel="google-cx"))
    first = await desk.input_text(sid, "I need a human agent.")
    case = first["escalation"]
    assert case["customerUid"] == "" and calls[(case["reason"], "customer_email")] == 0
    ticket = next(r["data"]["ticketId"] for r in case["dispatches"] if r["name"] == "ticket")
    before = desk.store.resources["tickets", ticket].copy()
    original = Desk._notify
    async def pair(self, channel, doc):
        if channel == "pairing":
            calls[(case["reason"], channel)] += 1
            assert doc["escalation"]["customerUid"] == PROFILE["uid"] and doc["escalation"]["pairedAfterCreation"]
            await upsert_service_ticket(self.store, doc, doc["escalation"])
            return {"externalId": "ZD-82", "requesterVerified": True, "routingVerified": True}
        return await original(self, channel, doc)
    monkeypatch.setattr(Desk, "_notify", pair)
    # PhoneCall.lookup alone supplies this identity after successful proof of control.
    await desk.store.update(sid, lambda row: row.update(customerUid=PROFILE["uid"], customerProfile=PROFILE.copy()))
    await asyncio.gather(desk.reconcile_phone_pairing(sid), Desk(desk.store).reconcile_phone_pairing(sid))
    assert calls[(case["reason"], "customer_email")] == 1
    await desk.select_menu(sid, 6)
    assert (await desk.get(sid))["serviceMenu"]["option"] == "6"
    after = desk.store.resources["tickets", ticket]
    assert after["sessionId"] == sid and after["customerUid"] == PROFILE["uid"] and after["priority"] == "urgent"
    assert before["customerUid"] == "" and after["zendeskTicketId"] == before["zendeskTicketId"]
    for channel in ("gmail","customer_email","pairing","zendesk","ledger","document"):
        assert calls[(case["reason"],channel)] == 1

async def test_safety_immediately_sends_customer_mail_once(workflow):
    desk,calls=workflow
    sid=(await desk.create(customer_profile=PROFILE))["id"]
    await desk.input_text(sid,"The fridge is producing smoke")
    assert calls[("SAFETY_HAZARD","gmail")]==1 and calls[("SAFETY_HAZARD","customer_email")]==1
    await asyncio.gather(desk.end_voice(sid),Desk(desk.store).end_voice(sid))
    assert calls[("SAFETY_HAZARD","customer_email")]==1

async def test_independent_technician_reply_and_resolution_stay_with_specialist_ticket(workflow, monkeypatch):
    from backend import staff_updates
    from backend.call_outcomes import service_ticket_id
    desk, _ = workflow
    sid = (await desk.create(customer_profile=PROFILE))["id"]
    supervisor = (await desk.input_text(sid, "The refrigerator is smoking"))["escalation"]
    specialist = (await desk.select_menu(sid, 5))["specialistCase"]
    assert (await desk.inbox(1, technical=True))[0]["reference"] == specialist["reference"]
    args = {"case_reason": specialist["reason"]}
    accepted = await desk.takeover(sid, **args)
    assert accepted["escalation"]["reference"] == specialist["reference"]
    assert accepted["escalation"]["status"] == "accepted"
    notices = []
    async def update(store, context, status, message, event):
        case = context["escalation"]
        notices.append((case["reference"], service_ticket_id(sid, case), status))
    monkeypatch.setattr(staff_updates, "case_update", update)
    await desk.supervisor_text(sid, "The technical service team is reviewing this.", request_id="qa-message", **args)
    await desk.resolve(sid, **args)
    assert notices == [(specialist["reference"], service_ticket_id(sid,specialist), status)
                       for status in ("In review", "Resolved")]
    assert service_ticket_id(sid,specialist) != service_ticket_id(sid,supervisor)
    current = await desk.get(sid)
    assert current["escalation"]["reference"] == supervisor["reference"]
    assert current["escalation"]["status"] == "waiting" and current["specialistCase"]["status"] == "resolved"
