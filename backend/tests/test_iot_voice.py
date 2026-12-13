"""Voice, phone and dispatch must report the selected customer's actual device receipts."""
import time

import pytest
from fastapi import HTTPException

from backend import field_jobs, iot_gateway, iot_voice
from backend.iot_models import Ack, Enrollment
from backend.service import Desk
from backend.storage import MemoryStore, now
from backend.voice import customer_context
from backend.voice_facts import voice_facts

OWNER = {"uid":"house1", "email":"owner@example.test"}
OTHER = {"uid":"house2", "email":"other@example.test"}


def line(id, text, who="caller"):
    return {"id": id, "speaker": who, "text": text}


async def enrolled(store, identity, room="Living Room"):
    result = await iot_gateway.enroll(store, identity, Enrollment(appliance="AC", room=room, brand="LG", bridgeMode="ir", probe=True,
                      capabilities=["RUN_DIAGNOSTICS", "SOFT_RESET", "IR_SET_TEMP"]))
    did = result["device"]["id"]
    twin = store.resources["iot_devices", did]
    iot_gateway.apply_measurement(twin, {"receivedAt":now(), "measuredAtMs":int(time.time()*1000),
        "bootId":"old_boot_id", "source":"probe", "readings":{"coil_temp_c":29, "power_watts":42, "voltage_v":231, "fault_codes":["E4"]}})
    twin["activeAlert"] = {"severity":"HIGH_FAULT", "summary":"Possible compressor stall."}
    return did, result["apiKey"]


async def test_web_preload_is_owned_and_multi_device_selection_uses_actual_utterance(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    desk = Desk(MemoryStore())
    living, _ = await enrolled(desk.store, OWNER)
    bedroom, _ = await enrolled(desk.store, OWNER, "Bedroom")
    other, _ = await enrolled(desk.store, OTHER, "Secret Room")
    with pytest.raises(HTTPException) as err:
        await desk.create(customer_profile=OWNER, device_id=other)
    assert err.value.status_code == 404
    sid = (await desk.create(customer_profile=OWNER))["id"]
    await desk.store.update(sid, lambda d: d.update(transcript=[line("1", "Check my AC sensors.")]))
    read = {"operation":"diagnose","appliance":"AC"}
    choices = await desk.invoke(sid, "diagnose_or_reset_appliance", read)
    assert choices["status"] == "needs_input" and not choices["success"]
    assert {c["deviceId"] for c in voice_facts(choices)["deviceChoices"]} == {living, bedroom}
    await desk.store.update(sid, lambda d: d["transcript"].append(line("2", "The AC in my Living Room.")))
    wrong = await desk.invoke(sid, "diagnose_or_reset_appliance", {**read,"device_id":bedroom})
    assert wrong["status"] == "needs_input"
    got = voice_facts(await desk.invoke(sid, "diagnose_or_reset_appliance", read))
    assert got["iotDevice"]["deviceId"] == living and got["iotDevice"]["source"] == "hardware telemetry probe"
    assert got["iotDevice"]["diagnosis"] == "Possible compressor stall."
    assert got["sensorReadings"]["power_watts"] == 42
    pinned = await desk.create(customer_profile=OWNER, device_id=bedroom)
    saved = await desk.store.get(pinned["id"])
    assert customer_context(saved)["selectedDevice"]["deviceId"] == bedroom
    evidence = iot_voice.evidence(await desk.store.get(sid), "AC")
    note = iot_voice.service_note(evidence)
    assert all(x in note for x in ("Living Room", "42 W", "29 °C", "231 V", "E4", "probe"))
    assert iot_voice.evidence(saved, "television") == {}
    assert field_jobs.view({"iotDevice":evidence}, customer=False)["iotDevice"]["voltageV"] == 231


@pytest.mark.parametrize(("spoken","kind","params","expected"),[
    ("Please soft reset my Living Room AC", "SOFT_RESET", {}, True),
    ("If the AC fails, reset it tomorrow", "SOFT_RESET", {}, False),
    ("Please soft reset my AC telemetry collector now. After acknowledgement tell me the measured latency.", "SOFT_RESET", {}, True),
    ("Please soft reset my AC telemetry collector after the technician arrives", "SOFT_RESET", {}, False),
    ("Reset the AC. Tomorrow morning.", "SOFT_RESET", {}, False),
    ("Reset the AC. After I get home.", "SOFT_RESET", {}, False),
    ("मेरा एसी रीसेट कर दो। कल सुबह।", "SOFT_RESET", {}, False),
    ("என் ஏசியை நாளை ரீசெட் செய்யுங்கள்", "SOFT_RESET", {}, False),
    ("నా ఏసీ రేపు రీసెట్ చేయండి", "SOFT_RESET", {}, False),
    ("Do not reset the collector", "SOFT_RESET", {}, False),
    ("मेरा एसी रीसेट कर दो", "SOFT_RESET", {}, True),
    ("என் ஏசியை ரீசெட் செய்யுங்கள்", "SOFT_RESET", {}, True),
    ("నా ఏసీ రీసెట్ చేయండి", "SOFT_RESET", {}, True),
    ("Please set my AC temperature to 24 degrees", "IR_SET_TEMP", {"temperature_c":24}, True),
    ("Please set my AC temperature to 24 degrees", "IR_SET_TEMP", {"temperature_c":29}, False),
    ("Please set fan speed to low", "IR_SET_FAN_SPEED", {"fan_speed":"high"}, False),
    ("Could you change my AC to dry mode?", "IR_SET_MODE", {"mode":"dry"}, True),
    ("What would a power cycle do?", "POWER_CYCLE", {}, False),
])
def test_current_caller_must_request_exact_command(spoken, kind, params, expected):
    assert iot_voice.explicit_command({"transcript":[line("x", spoken)]}, kind, params) is expected


def test_unenrolled_device_name_cannot_redirect_a_confirmed_command():
    twin = {"appliance":"AC", "room":"Living Room", "brand":"LG"}
    assert iot_voice.conflicting_label("Reset my attic AC", twin)
    assert not iot_voice.conflicting_label("Reset my living room LG AC", twin)


async def test_confirmed_reset_requires_inspection_and_ack_or_remains_pending(monkeypatch):
    monkeypatch.setenv("VYLKOR_CONNECTORS", "live")
    desk = Desk(MemoryStore())
    did, key = await enrolled(desk.store, OWNER)
    sid = (await desk.create(customer_profile=OWNER, device_id=did))["id"]
    async def speak(id, utterance):
        await desk.store.update(sid, lambda row: row["transcript"].append(line(id, utterance)))
    await speak("1","Please reset my Living Room AC.")
    args = {"appliance":"AC","operation":"soft_reset"}
    premature = await desk.invoke(sid, "diagnose_or_reset_appliance", args)
    assert not premature["success"] and not desk.store.resources["iot_devices", did]["_commands"]
    await speak("2","Check my Living Room AC.")
    await desk.invoke(sid, "diagnose_or_reset_appliance", {**args,"operation":"diagnose"})
    await speak("3","Please soft reset my Living Room AC.")
    real_wait = iot_gateway.wait_for_command
    async def quick(store, owner, ident, cid, timeout=0):
        return await real_wait(store, owner, ident, cid, timeout=0)
    monkeypatch.setattr(iot_gateway, "wait_for_command", quick)
    pending = await desk.invoke(sid, "diagnose_or_reset_appliance", args)
    assert pending.get("commandStatus") == "QUEUED", pending.get("error")
    assert not pending["success"] and not pending["resetVerified"]
    pending2 = await desk.invoke(sid, "diagnose_or_reset_appliance", args)
    assert pending2["externalId"] == pending["externalId"]
    auth = iot_gateway.bridge_check(key)
    commands = await iot_gateway.pending_commands(desk.store, did, auth)
    assert len(commands) == 1 and commands[0]["id"] == pending["externalId"]
    async def published(*_args):
        return "local-transport-receipt"
    monkeypatch.setattr(iot_gateway,"publish_record",published)
    from backend.iot_models import Readings
    clock = int(time.time()*1000)
    await iot_gateway.acknowledge(desk.store, did, pending["externalId"], auth, Ack(bootId="new_boot_id", executionId="reset_ack_1234",
        measuredAtMs=clock, readings=Readings(coil_temp_c=29, power_watts=42, voltage_v=231, fault_codes=["E4"], uptime_s=1)))
    await speak("4","Check my AC sensors now.")
    verified = voice_facts(await desk.invoke(sid, "diagnose_or_reset_appliance", {**args,"operation":"diagnose"}))
    assert verified["commandStatus"] == "EXECUTED" and verified["resetVerified"] and verified["roundTripMs"] >= 0
    assert verified["iotDevice"]["faultCodes"] == ["E4"]


@pytest.mark.parametrize("line", [
    "నా ఏసీకి శుక్రవారం, డిసెంబర్ 18వ తేదీ ఉదయం 10:00 గంటలకు టెక్నీషియన్ సందర్శన బుక్ చేయండి.",
    "शुक्रवार, 18 दिसंबर सुबह 10:00 बजे एसी तकनीशियन बुक करें।",
    "வெள்ளிக்கிழமை டிசம்பர் 18ஆம் தேதி காலை 10:00 மணிக்கு வருகையை பதிவு செய்யுங்கள்.",
])
def test_named_visit_day_in_native_transcription(line):
    from datetime import date
    from vylkor_mcp.appointment_time import visit_slot
    assert visit_slot(line, date(2026, 12, 13)) == "2026-12-18T10:00:00+05:30"
    assert visit_slot(line.replace("శుక్రవారం", "సోమవారం").replace("शुक्रवार","सोमवार").replace("வெள்ளிக்கிழமை","திங்கட்கிழமை"),
                      date(2026, 12, 13)) is None
