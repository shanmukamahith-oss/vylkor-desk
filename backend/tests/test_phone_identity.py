import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from backend import phone_identity as identity
from backend.phone import PhoneCall, find_profile
from backend.service import Desk
from backend.storage import MemoryStore

NUMBER = "+12025550144"
EMAIL = "caller@example.org"


def call(desk=None, session="guest-journey"):
    return PhoneCall(desk or Desk(MemoryStore()), session, NUMBER, "1")


async def talk(c, text, prompt=""):
    state = await c.start()
    c.turn = str(1 + sum(t["speaker"] == "caller" for t in state["transcript"]))
    await c.caller_turn(text, prompt)


def sender(monkeypatch):
    deliver = AsyncMock()
    monkeypatch.setattr(identity, "deliver_code", deliver)
    return deliver


async def test_unknown_caller_can_verify_and_supply_service_address_after_pairing(monkeypatch):
    send = sender(monkeypatch)
    c = call()
    assert (await c.lookup(""))["nextAction"] == "ask_caller_email"
    assert (await identity.verify_contact(c, email=EMAIL))["status"] == "caller_turn_required"
    await talk(c, "Please send it to caller at example dot org. My name is Sam.")
    result = await identity.verify_contact(c, email=EMAIL, name="Sam")
    assert result == {"verified": False, "status": "enter_code"}
    code = send.await_args.args[1]
    assert (await identity.verify_contact(c, email=EMAIL))["status"] == "enter_code"
    send.assert_awaited_once()
    assert not (await c.start()).get("customerUid")
    await talk(c, " ".join(code), "Enter the verification code.")
    profile = (await c.start())["customerProfile"]
    assert profile["email"] == EMAIL and profile["uid"].startswith("phone.guest.")
    assert code not in str((await c.start())["transcript"])
    await talk(c, "The address is 12 Garden Street, Pune, Maharashtra, postal code 411001.")
    assert (await identity.verify_contact(c, service_address="12 Garden Street", city="Pune", state="Maharashtra",
                                          postal_code="411001"))["verified"]
    saved = c.desk.store.resources["users", profile["uid"]]
    assert saved["address"] == {"line1":"12 Garden Street", "city":"Pune", "state":"Maharashtra","pincode":"411001"}
    assert saved["name"] == "Sam" and saved["phone"] == NUMBER and not saved.get("location")
    assert (await identity.verify_contact(c, city="London"))["status"] == "repeat_contact_field"
    assert not await find_profile(c.desk.store, NUMBER)


async def test_registered_mailbox_bound_and_guest_cannot_adopt_registered_identity(monkeypatch):
    send = sender(monkeypatch)
    c = call()
    registered = {"uid":"google-member","phone":NUMBER[1:], "name":"Priya", "email":"member@example.org",
                  "location":{"lat":17.5,"lng":78.4}}
    c.desk.store.resources["users", registered["uid"]] = registered
    receipt = await c.lookup("")
    assert receipt["recognized"] and registered["email"] not in str(receipt)
    await talk(c, "Yes, please send my code.")
    assert (await identity.verify_contact(c))["status"] == "enter_code"
    address, code, _ = send.await_args.args
    assert address == registered["email"]
    other = call(c.desk, "other-session")
    await talk(other, "Yes, send the code to my email.")
    assert not (await other.lookup(code))["verified"]
    assert (await c.lookup(code))["firstName"] == "Priya"
    assert (await c.start())["customerProfile"]["location"] == registered["location"]
    await talk(other, "My name is Sam. Use caller@example.org.")
    await identity.verify_contact(other, email=EMAIL, name="Sam")
    assert (await other.lookup(send.await_args.args[1]))["verified"]
    assert (await other.start())["customerUid"] != registered["uid"]
    assert c.desk.store.resources["users", registered["uid"]] == registered


async def test_repeated_competing_requests_and_unverified_destinations(monkeypatch):
    send = sender(monkeypatch)
    c = call()
    await talk(c, "I need help with my fan.")
    assert (await identity.verify_contact(c, email="unsolicited@example.org"))["status"] == "ask_caller_email"
    send.assert_not_called()
    await talk(c, "Please verify caller@example.org.")
    results = await asyncio.gather(*(identity.verify_contact(c, email=EMAIL) for _ in range(3)))
    assert all(r["status"] in {"enter_code", "pending"} for r in results)
    send.assert_awaited_once()
    correct = send.await_args.args[1]
    wrong = "111111" if correct != "111111" else "222222"
    for _ in range(5):
        assert not (await c.lookup(wrong))["verified"]
    assert not (await c.lookup(correct))["verified"]
    assert not (await c.start())["customerUid"]


async def test_expired_or_indeterminate_mail_never_binds_or_resends(monkeypatch):
    send = sender(monkeypatch)
    send.side_effect = TimeoutError()
    c = call()
    await talk(c, "Please use caller@example.org.")
    assert (await identity.verify_contact(c, email=EMAIL))["status"] == "delivery_unconfirmed"
    assert (await identity.verify_contact(c, email=EMAIL))["status"] == "delivery_unconfirmed"
    send.assert_awaited_once()
    assert not (await c.lookup(send.await_args.args[1]))["verified"]
    await c.desk.store.update(c.sid, lambda d: d["_phoneContact"].update(expires=time.time()-1))
    assert not (await c.lookup(send.await_args.args[1]))["verified"]


async def test_legacy_local_international_and_ambiguous_profiles():
    c = call()
    local = "80000" + "12345"
    for fmt in [local, "91"+local, "+91"+local]:
        c.desk.store.resources["users", "a"] = {"uid":"a", "phone":fmt, "email":"a@example.org"}
        for incoming in [local, "91"+local, "+91"+local]:
            assert (await find_profile(c.desk.store, incoming))["uid"] == "a"
    c.desk.store.resources["users", "b"] = {"uid":"b", "phone":"91"+local, "email":"b@example.org"}
    assert not await find_profile(c.desk.store, local)
    assert (await find_profile(c.desk.store, local, "b@example.org"))["uid"] == "b"


@pytest.mark.parametrize("said",["one two three four five six","१ २ ३ ४ ५ ६","ఒకటి రెండు మూడు నాలుగు ఐదు ఆరు",
                                 "The code is 12 34 56 thank you"])
def test_six_spoken_or_native_digits_are_redacted(said):
    code, redacted = identity.spoken_code(said)
    assert code == "123456" and "[private digits]" in redacted and code not in redacted


def test_otp_recipient_is_a_whole_mailbox():
    assert identity.email_mentioned(EMAIL, "Please send to caller@example.org. Thank you.")
    assert not identity.email_mentioned(EMAIL, "Use nextcaller@example.org or caller@example.org.evil")


async def test_verified_guest_can_pair_a_new_matching_portal_once_before_committed_actions(monkeypatch):
    from backend.customer_auth import mac
    send = sender(monkeypatch)
    c = call()
    await talk(c, "Email caller@example.org please.")
    await identity.verify_contact(c, email=EMAIL)
    mail_code = send.await_args.args[1]
    assert (await c.lookup(mail_code))["verified"]
    assert (await c.lookup(mail_code))["verified"]
    uid = (await c.start())["customerUid"]
    real_uid = "new-google-member"
    c.desk.store.resources["users", real_uid] = {"uid":real_uid, "email":EMAIL, "phone":NUMBER, "name":"Sam"}
    portal_code = "654321" if mail_code != "654321" else "234567"
    c.desk.store.resources["vylkor_phone_codes", real_uid] = {
        "digest":mac("phone-code", "|".join([real_uid, NUMBER, portal_code])), "expires":time.time()+120}
    assert not (await c.lookup("000000" if mail_code != "000000" else "000001"))["verified"]
    assert (await c.start())["customerUid"] == uid
    assert (await c.lookup(portal_code))["verified"] and (await c.start())["customerUid"] == real_uid
