from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from backend import field_mail
from backend.iot_alerts import process_event
from backend.iot_rules import classify, clears_alert
from backend.service import Desk
from backend.storage import MemoryStore, counters


@pytest.mark.parametrize("sample,level", [
    ({"voltage_v": 179.9}, "CRITICAL_SAFETY"), ({"voltage_v": 180}, "HEALTHY"),
    ({"voltage_v": 260}, "HEALTHY"), ({"voltage_v": 260.1}, "CRITICAL_SAFETY"),
    ({"power_state": "on", "power_watts": 15}, "HIGH_FAULT"), ({"power_state": "on", "power_watts": 95}, "HIGH_FAULT"),
    ({"power_state": "off", "power_watts": 42}, "HEALTHY"),
    ({"mode": "cool", "coil_temp_c": 24}, "HEALTHY"), ({"mode": "cool", "coil_temp_c": 24.1}, "HIGH_FAULT"),
    ({"wifi_rssi_dbm": -82}, "HEALTHY"), ({"wifi_rssi_dbm": -83}, "WARNING"),
    ({"compressor_current_a": 10}, "HEALTHY"), ({"compressor_current_a": 12, "rated_compressor_current_a": 10}, "WARNING"),
    ({"filter_life_pct": 10}, "WARNING"), ({"fault_codes": ["CH05"]}, "HIGH_FAULT"),
])
def test_threshold(sample, level):
    assert classify({"appliance": "AC"}, sample)["severity"] == level


def test_gas_and_partial_recovery():
    alert = classify({"appliance": "AC"}, {"voltage_v": 274, "fault_codes": ["OVERHEAT", "GAS_LEAK"]})
    assert alert["code"] == "GAS_LEAK" and "breakers untouched" in alert["advice"]
    assert not clears_alert({}, {"uptime_s": 10}, alert)
    assert not clears_alert({}, {"voltage_v": 230, "fault_codes": []}, alert)
    assert clears_alert({}, {"voltage_v": 230, "fault_codes": [], "local_interlock_ok": True}, alert)
    assert classify({"appliance": "television"}, {"power_state": "on", "power_watts": 42})["severity"] == "HEALTHY"


def fixture():
    store = MemoryStore()
    desk = Desk(store)
    device = {"id": "test-bridge", "ownerUid": "verified-sub", "ownerEmail": "owner@example.test", "room": "Lab", "brand": "Generic",
              "appliance": "AC", "probe": True, "_history": {}}
    store.resources[("iot_devices", device["id"])] = device
    return store, desk, device


def packet(store, device, sequence, readings):
    row = {"id": f"sample-{sequence}", "sequence": sequence, "measuredAtMs": 2_000_000 + 5000 * sequence,
           "receivedAt": "2026-12-13T08:00:00+00:00", "source": "probe", "readings": readings}
    store.resources[("iot_devices", device["id"])]["_history"][row["id"]] = deepcopy(row)
    return row


async def test_repeat_and_out_of_order_push(monkeypatch):
    store, desk, device = fixture()
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.test")
    mail = AsyncMock(return_value={"messageId": "accepted-by-fixture"})
    monkeypatch.setattr(field_mail, "send", mail)
    one = packet(store, device, 1, {"power_watts": 42, "fault_codes": ["E4"]})
    sparse = packet(store, device, 2, {"uptime_s": 44})
    repeat = packet(store, device, 3, {"power_watts": 43, "fault_codes": ["E4"]})
    for event in (sparse, repeat, one, one):
        await process_event(desk, device, event)
    mail.assert_awaited_once()
    assert mail.await_args.args[0] == device["ownerEmail"]
    assert "Talk to Vylkor" in mail.await_args.kwargs["primary"][0] and "?deviceAlert=" in mail.await_args.kwargs["primary"][1]
    twin = store.resources[("iot_devices", device["id"])]
    assert twin["activeAlert"]["severity"] == "HIGH_FAULT" and twin["activeAlert"]["eventId"] == repeat["id"]
    recovery = packet(store, device, 4, {"fault_codes": [], "mode": "cool", "power_state": "on", "power_watts": 1480, "coil_temp_c": 9.4})
    await process_event(desk, device, recovery)
    assert store.resources[("iot_devices", device["id"])]["activeAlert"] is None
    await process_event(desk, device, repeat)
    assert store.resources[("iot_devices", device["id"])]["activeAlert"] is None


async def test_critical_case_once_no_voice_usage(monkeypatch):
    from backend.iot_alerts import send_alert_mail
    store, desk, device = fixture()
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.test")
    mail = AsyncMock(return_value={"messageId": "accepted-by-fixture"})
    monkeypatch.setattr(field_mail, "send", mail)
    async def notify(channel, doc):
        if channel == "customer_email":
            return await send_alert_mail(store, doc["_iotAlertId"])
        return {"externalId": channel, "ticketingMode": "FIRESTORE NATIVE"} if channel == "zendesk" else {"externalId": channel}
    routed = AsyncMock(side_effect=notify)
    monkeypatch.setattr(desk, "_notify", routed)
    for i in range(1, 3):
        event = packet(store, device, i, {"voltage_v": 274, "fault_codes": ["OVERHEAT"]})
        await process_event(desk, device, event)
    assert len(store.docs) == len(store.escalations) == 1
    case = next(iter(store.escalations.values()))
    assert case["sourceChannel"] == "iot" and case["routingStatus"] == "verified"
    assert "274 V" in case["summary"] and case["summary"].startswith("Judge probe")
    assert counters(next(iter(store.docs.values())))["calls"] == 0
    mail.assert_awaited_once()
    assert [call.args[0] for call in routed.await_args_list].count("gmail") == 1
