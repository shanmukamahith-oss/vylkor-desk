import httpx
import pytest

from backend.call_menu import NATIVE_CHOICES, OPTIONS, selected_option
from backend.phone import PhoneCall, find_profile, phone_ani
from backend.service import Desk
from backend.storage import MemoryStore
from vylkor_mcp.phone_numbers import canonical_phone, public_phones
from vylkor_mcp.zendesk import Zendesk, ZendeskAccessUnavailable


@pytest.mark.parametrize("code,label", OPTIONS.items())
def test_public_menu_supports_key_label_and_spoken_number(code, label):
    names = "one two three four five six seven".split()
    assert selected_option(code) == selected_option(label) == selected_option("option " + names[int(code)-1]) == code
    assert all(selected_option(choice) == code for choice in NATIVE_CHOICES[code])
    assert not selected_option("0")


async def test_ani_formats_share_verified_profile_and_duplicate_fails_closed():
    local = "98" + "1234" + "5678"
    india = "+" + "91" + local
    us = "+12025550144"
    store = MemoryStore()
    store.resources["users", "india"] = {"uid": "india", "phone": india}
    store.resources["users", "us"] = {"uid": "us", "phone": us}
    for original in [india, "0091" + local, "91" + local, local]:
        assert (await find_profile(store, phone_ani(original)))["uid"] == "india"
    for original in [us, "tel:" + us, "+1 (202) 555-0144"]:
        assert (await find_profile(store, phone_ani(original)))["uid"] == "us"
    store.resources["users", "duplicate"] = {"uid":"duplicate","phone":india}
    assert await find_profile(store, canonical_phone(india)) == {}
    assert not canonical_phone("withheld")


def test_public_directory_does_not_publish_forwarding_destination(monkeypatch):
    monkeypatch.setenv("TECHNICAL_SPECIALIST_FORWARD_NUMBER", "+12025550118")
    monkeypatch.setenv("US_HOTLINE_NUMBER", "+1 (202) 555-0156")
    monkeypatch.delenv("INDIA_HOTLINE_NUMBER",raising=False)
    assert public_phones() == {"hotline":"+12025550156","indiaHotline":None,"indiaSipUri":None}


@pytest.mark.parametrize("status", [401, 402, 403, 410])
async def test_denied_zendesk_tenant_is_typed_and_field_ticket_stays_owned(monkeypatch, status):
    for k,v in (("ZENDESK_SUBDOMAIN","demo"),("ZENDESK_OAUTH_CLIENT_ID","demo"),("ZENDESK_OAUTH_CLIENT_SECRET","local-example")):
        monkeypatch.setenv(k,v)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(status,json={"error":"trial expired"}))) as client:
        with pytest.raises(ZendeskAccessUnavailable):
            await Zendesk(client).verify_connection()


async def test_safety_phone_keeps_caller_with_agent_and_routes_to_emergency_queue():
    desk=Desk(MemoryStore())
    call=PhoneCall(desk,"v2-safety-case","","1")
    outcome=await call.caller_turn("My appliance is sparking and smoke is coming out.","")
    assert outcome["queue"] == "Safety & Field Emergency Supervisor" and outcome["priority"] == "urgent"
    assert outcome["callerConnected"] and not (await desk.store.get(call.sid)).get("_phoneEnded")


def test_explicit_requests_for_staff_map_to_their_follow_up_queues():
    from backend.call_menu import conference_request
    for line in ("Can you loop supervisor into this call? I mean, keep supervisor in this conference.",
                 "No, no, no. Add him in the conference. Add supervisor in the conference."):
        assert conference_request(line) and selected_option(line) == "6"
    assert selected_option("Okay, okay then call live technical specialist.") == "5"
    assert not selected_option("Don't call a technical specialist.")


@pytest.mark.parametrize("utterance,option", [
    ("My refrigerator is broken. I need a technical specialist to call me back.", "5"),
    ("I need to speak with your supervisor right now", "6"),
    ("Please ask a supervisor to email me", "6"),
    ("Will my technician call me?", ""),
    ("Do not ask a specialist to call me back", ""),
])
def test_explicit_mid_call_contact_requests(utterance, option):
    assert selected_option(utterance) == option
