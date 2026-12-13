import asyncio
import base64
from copy import deepcopy
import hashlib
import json
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from backend import iot_bus, iot_gateway as gw
from backend.iot_models import Ack, Enrollment, Telemetry
from backend.iot_store import DEVICES, HISTORY_LIMIT, load_device
from backend.service import Desk
from backend.storage import MemoryStore
from backend.tests.test_api import browser, signin


OWNER = {"uid": "customer-qa", "email": "qa@example.invalid", "name": "Person"}
HEALTH = {"power_state": "on", "power_watts": 1480, "coil_temp_c": 9.4, "voltage_v": 231,
          "local_interlock_ok": True, "fault_codes": [], "mode": "cool", "uptime_s": 123}
PAIR = {"appliance": "AC", "brand": "LG", "model": "AC", "room": "Living room", "bridgeMode": "ir",
        "capabilities": ["RUN_DIAGNOSTICS", "SOFT_RESET", "IR_POWER_TOGGLE", "IR_SET_TEMP"]}


def packet(did, readings, **overrides):
    return Telemetry.model_validate({"deviceId": did, "eventId": uuid4().hex, "bootId": "boot-unit-one",
                                     "measuredAtMs": gw.millis(), "readings": readings, **overrides})


@pytest.fixture
def native_bus(monkeypatch):
    messages = []
    async def publish(event):
        messages.append(deepcopy(event))
        return str(len(messages) + 100)
    monkeypatch.setattr(iot_bus, "publish", publish)
    return messages


def test_real_routes_pair_rotate_revoke_remove_and_csrf(browser, monkeypatch, native_bus):
    store, client = browser
    path = "/api/iot/devices"
    assert client.get(path).status_code == 401
    csrf = signin(browser, monkeypatch)
    assert client.post(path, json=PAIR).status_code == 403
    pair = client.post(path, json=PAIR, headers=csrf)
    assert pair.status_code == 201, pair.text
    result = pair.json()
    did, key = result["device"]["id"], result["apiKey"]
    route = path + "/" + did
    assert result["device"]["online"] is False
    assert key.startswith("vdk_") and key not in str(store.resources)
    assert store.resources[(DEVICES, did)]["_keyHash"] == hashlib.sha256(key.encode()).hexdigest()
    assert key not in client.get(path).text and "_keyHash" not in client.get(route).text
    sample = packet(did, HEALTH).model_dump(exclude_none=True)
    assert client.post("/api/iot/telemetry", json=sample, headers=csrf).status_code == 403
    with TestClient(client.app, base_url="https://testserver") as bridge:
        def send(proof):
            return bridge.post("/api/iot/telemetry", json=sample, headers={"X-Vylkor-Device-Key": proof})
        assert send("bad-key").status_code == 401
        assert send(key).status_code == 200
        assert send(key).json()["messageId"] == "101" and len(native_bus) == 1
        rotated = client.post(route + "/rotate-key", headers=csrf).json()
        assert rotated["device"]["online"] is False and rotated["apiKey"] != key
        assert send(key).status_code == 401
        sample = packet(did, HEALTH).model_dump(exclude_none=True)
        assert send(rotated["apiKey"]).status_code == 200
        assert client.post(route + "/revoke", headers=csrf).json()["device"]["keyActive"] is False
        assert send(rotated["apiKey"]).status_code == 401
        assert client.delete(route, headers=csrf).json() == {"removed": True}
        assert client.get(route).status_code == 404
        assert client.get(path).json() == {"devices": []}


async def test_cross_owner_isolation_and_input_constraints(native_bus):
    store = MemoryStore()
    result = await gw.enroll(store, OWNER, Enrollment.model_validate(PAIR))
    did = result["device"]["id"]
    with pytest.raises(HTTPException) as wrong:
        await gw.get_device(store, "other-owner", did)
    assert wrong.value.status_code == 404
    assert await gw.list_devices(store, "other-owner") == []
    with pytest.raises(HTTPException):
        await gw.ingest(store, gw.bridge_check(None, OWNER["uid"]), packet(did, HEALTH))
    with pytest.raises(HTTPException):
        await gw.enroll(store, OWNER, Enrollment.model_validate({**PAIR, "appliance": "water heater", "capabilities": ["IR_POWER_TOGGLE"]}))
    with pytest.raises(HTTPException):
        await gw.enroll(store, OWNER, Enrollment.model_validate({**PAIR, "brand": "generic"}))
    browser_pair = await gw.enroll(store, OWNER, Enrollment.model_validate({**PAIR, "bridgeMode": "browser", "capabilities": None}))
    auth = gw.bridge_check(None, OWNER["uid"])
    bid = browser_pair["device"]["id"]
    with pytest.raises(HTTPException) as spoof:
        await gw.ingest(store, auth, packet(bid, HEALTH))
    assert spoof.value.status_code == 422
    await gw.ingest(store, auth, packet(bid, {"uptime_s": 1, "network_online": True}))
    assert (await gw.get_device(store, OWNER["uid"], bid))["source"] == "browser"


async def test_publish_retry_duplicate_out_of_order_and_bounded_history(monkeypatch):
    store, deps = MemoryStore(), []
    result = await gw.enroll(store, OWNER, Enrollment.model_validate({**PAIR, "probe": True}))
    did = result["device"]["id"]
    auth = gw.bridge_check(None, OWNER["uid"])
    async def publish(event):
        deps.append(event["id"])
        if len(deps) == 1:
            raise HTTPException(503, "provider unavailable")
        return str(len(deps))
    monkeypatch.setattr(iot_bus, "publish", publish)
    ts = gw.millis()
    first = packet(did, HEALTH, measuredAtMs=ts)
    with pytest.raises(HTTPException):
        await gw.ingest(store, auth, first)
    assert (await gw.get_device(store, OWNER["uid"], did))["online"]
    second = packet(did, HEALTH, measuredAtMs=ts+1)
    await gw.ingest(store, auth, second)
    assert deps == [first.eventId, second.eventId, first.eventId]
    assert (await gw.ingest(store, auth, first))["messageId"] == "3"
    desk = Desk(store)
    await gw.process_delivery(desk, did, second.eventId, "2")
    await gw.process_delivery(desk, did, first.eventId, "3")
    await gw.process_delivery(desk, did, second.eventId, "20")
    assert (await gw.get_device(store, OWNER["uid"], did))["lastPubsubMessageId"] == "2"
    with pytest.raises(HTTPException):
        await gw.ingest(store, auth, packet(did, {"uptime_s": 4}, eventId=second.eventId, measuredAtMs=ts+1))
    for i in range(2, HISTORY_LIMIT + 4):
        item = packet(did, HEALTH, measuredAtMs=ts+i)
        resp = await gw.ingest(store, auth, item)
        await gw.process_delivery(desk, did, item.eventId, resp["messageId"])
    recent = (await gw.detail(store, OWNER["uid"], did))["readings"]
    assert len(recent) == HISTORY_LIMIT
    assert recent[0]["sequence"] > recent[-1]["sequence"]
    assert len([key for col, key in store.resources if col == f"{DEVICES}/{did}/telemetry_readings"]) == HISTORY_LIMIT
    with pytest.raises(HTTPException):
        await gw.ingest(store, auth, first)


async def test_safety_latch_interlocks_delivery_and_verified_feedback(native_bus):
    store = MemoryStore()
    result = await gw.enroll(store, OWNER, Enrollment.model_validate(PAIR))
    did, uid = result["device"]["id"], OWNER["uid"]
    auth = gw.bridge_check(result["apiKey"])
    async def send(sample):
        return await gw.ingest(store, auth, packet(did, sample))
    async def cmd(kind, params=None, rid=None):
        return await gw.queue_command(store, uid, did, kind, params or {}, rid or uuid4().hex)
    await send(HEALTH)
    first = await cmd("IR_SET_TEMP", {"temperature_c": 24})
    await send({**HEALTH, "voltage_v": 274})
    assert not await gw.pending_commands(store, did, auth)
    assert (await gw.wait_for_command(store, uid, did, first["id"], 0))["status"] == "TIMEOUT"
    await send({"uptime_s": 3})
    for kind in ("SOFT_RESET", "IR_POWER_TOGGLE"):
        with pytest.raises(HTTPException):
            await cmd(kind)
    await send(HEALTH)
    req = uuid4().hex
    current = await cmd("IR_SET_TEMP", {"temperature_c": 24}, req)
    assert (await cmd("IR_SET_TEMP", {"temperature_c": 24}, req))["id"] == current["id"]
    with pytest.raises(HTTPException):
        await cmd("IR_SET_TEMP", {"temperature_c": 25}, req)
    results = await asyncio.gather(gw.pending_commands(store, did, auth), gw.pending_commands(store, did, auth))
    assert sorted(map(len, results)) == [0, 1]
    payload = dict(bootId="boot-unit-one", executionId=uuid4().hex, measuredAtMs=gw.millis(),
                   readings={**HEALTH, "setpoint_c": 23})
    with pytest.raises(HTTPException):
        await gw.acknowledge(store, did, current["id"], auth, Ack.model_validate(payload))
    payload["readings"]["setpoint_c"] = 24
    ack = Ack.model_validate(payload)
    ok = await gw.acknowledge(store, did, current["id"], auth, ack)
    assert ok["status"] == "EXECUTED" and ok["roundTripMs"] >= 0
    assert await gw.acknowledge(store, did, current["id"], auth, ack) == ok
    child = store.resources[(f"{DEVICES}/{did}/commands", current["id"])]
    assert child["readings"]["setpoint_c"] == 24 and child["status"] == "EXECUTED"
    seq = (await load_device(store, did))["_seq"]
    with pytest.raises(HTTPException):
        await gw.acknowledge(store, did, current["id"], auth, Ack.model_validate({**payload, "executionId": uuid4().hex}))
    assert (await load_device(store, did))["_seq"] == seq


def test_ws_receives_and_closes_on_credential_rotation(browser, monkeypatch, native_bus):
    _, client = browser
    csrf = signin(browser, monkeypatch)
    pair = client.post("/api/iot/devices", headers=csrf, json=PAIR).json()
    did, key = pair["device"]["id"], pair["apiKey"]
    with TestClient(client.app, base_url="https://testserver") as bridge:
        header = {"X-Vylkor-Device-Key": key}
        assert bridge.post("/api/iot/telemetry", headers=header, json=packet(did, HEALTH).model_dump(exclude_none=True)).is_success
        with bridge.websocket_connect("/ws/iot/" + did, headers=header) as ws:
            assert ws.receive_json()["type"] == "ready"
            p = f"/api/iot/devices/{did}"
            cmd = client.post(p + "/commands", headers=csrf, json={"type": "SOFT_RESET", "requestId": uuid4().hex}).json()["command"]
            assert cmd["status"] == "QUEUED"
            item, = ws.receive_json()["commands"]
            assert item["id"] == cmd["id"] and item["status"] == "DELIVERED"
            payload = {"bootId":"boot-unit-two", "measuredAtMs":gw.millis(), "executionId":uuid4().hex, "readings": {"uptime_s": 0}}
            ack = bridge.post(p + "/commands/" + cmd["id"] + "/ack", headers=header, json=payload)
            assert ack.is_success and ack.json()["command"]["status"] == "EXECUTED"
            client.post(p + "/rotate-key", headers=csrf).raise_for_status()
            assert ws.receive()["code"] == 1008


def test_google_push_identity_subscription_and_stored_event(browser, monkeypatch, native_bus):
    _, client = browser
    csrf = signin(browser, monkeypatch)
    pair = client.post("/api/iot/devices", headers=csrf, json={**PAIR, "probe": True}).json()
    did = pair["device"]["id"]
    sample = packet(did, HEALTH)
    client.post("/api/iot/telemetry", headers=csrf, json=sample.model_dump(exclude_none=True)).raise_for_status()
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "unit-test-proj")
    monkeypatch.setenv("VYLKOR_IOT_PUSH_AUDIENCE", "https://unit.invalid")
    monkeypatch.setenv("VYLKOR_IOT_PUSH_ACCOUNT", "push@unit.invalid")
    claimed = {"email":"wrong@unit.invalid","email_verified":True}
    def verify(_, transport, audience):
        assert audience == "https://unit.invalid"
        return claimed
    monkeypatch.setattr(iot_bus, "verify_oauth2_token", verify)
    with TestClient(client.app, base_url="https://testserver") as bridge:
        authentic = {"Authorization":"Bearer fixture-only"}
        # The push names an event, but only the persisted, bridge-authenticated readings may affect the twin.
        data = base64.b64encode(json.dumps({"deviceId":did,"id":sample.eventId,"readings":{"voltage_v":500}}).encode()).decode()
        sub = "projects/unit-test-proj/subscriptions/vylkor-iot-telemetry-push"
        body = {"subscription":sub, "message":{"messageId":"101", "data":data}}
        url = "/api/iot/pubsub-push"
        assert bridge.post(url,json=body).status_code == 401
        assert bridge.post(url,json=body,headers=authentic).status_code == 403
        claimed["email"] = "push@unit.invalid"
        assert bridge.post(url,json={**body,"subscription":"elsewhere"},headers=authentic).status_code == 403
        assert bridge.post(url,json=body,headers=authentic).status_code == 204
        assert bridge.post(url,json=body,headers=authentic).status_code == 204
    result = client.get("/api/iot/devices/" + did).json()
    assert result["device"]["lastPubsubMessageId"] == "101" and result["device"]["activeAlert"] is None
    assert result["readings"][0]["deliveredAt"]


async def test_expired_commands_cannot_execute_or_resurrect(native_bus, monkeypatch):
    store = MemoryStore()
    result = await gw.enroll(store, OWNER, Enrollment.model_validate(PAIR))
    did = result["device"]["id"]
    auth = gw.bridge_check(result["apiKey"])
    ts = gw.millis()
    monkeypatch.setattr(gw, "millis", lambda: ts)
    await gw.ingest(store, auth, packet(did, HEALTH))
    req = uuid4().hex
    cmd = await gw.queue_command(store, OWNER["uid"], did, "SOFT_RESET", {}, req)
    assert await gw.pending_commands(store, did, auth)
    ts += gw.COMMAND_TTL_MS + 1
    payload = Ack.model_validate(dict(bootId="boot-next", executionId=uuid4().hex, measuredAtMs=ts, readings={"uptime_s":0}))
    with pytest.raises(HTTPException):
        await gw.acknowledge(store, did, cmd["id"], auth, payload)
    assert (await gw.queue_command(store, OWNER["uid"], did, "SOFT_RESET", {}, req))["status"] == "TIMEOUT"
    ts += gw.FRESH_MS
    with pytest.raises(HTTPException):
        await gw.queue_command(store, OWNER["uid"], did, "SOFT_RESET", {}, uuid4().hex)
