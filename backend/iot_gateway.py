"""Owner-scoped V3 appliance gateway, event handoff and acknowledged command queue."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import deepcopy
from hashlib import sha256
import hmac
import re
import secrets
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from . import iot_bus
from .iot_models import Ack, CommandRequest, Enrollment, Telemetry
from .iot_store import COMMAND_LIMIT, HISTORY_LIMIT, load_device, mutate_device, owner_devices, require_device
from .storage import Doc, Store, now

if TYPE_CHECKING:
    from .service import Desk

FRESH_MS = 120_000
COMMAND_TTL_MS = 45_000
DEVICE_PATTERN = re.compile(r"^IOT-[0-9a-f]{32}$")
CREDENTIAL_PATTERN = re.compile(r"^vdk_[A-Za-z0-9_-]{43}$")
BROWSER_READINGS = {"uptime_s", "firmware_version", "wifi_rssi_dbm", "network_rtt_ms", "network_online"}
BASE_CAPABILITIES = {"RUN_DIAGNOSTICS", "SOFT_RESET"}
IR_BRANDS = {"lg", "samsung", "sony", "daikin", "voltas", "whirlpool", "bosch", "panasonic", "hitachi", "mitsubishi", "haier"}
DeviceAuth = Callable[[Doc], None]


def millis() -> int:
    return time.time_ns() // 1_000_000


def key_pair() -> tuple[str, str]:
    key = "vdk_" + secrets.token_urlsafe(32)
    return key, sha256(key.encode()).hexdigest()


def owner_check(uid: str) -> DeviceAuth:
    def verify(row: Doc) -> None:
        require_device(row)
        if row["ownerUid"] != uid:
            raise HTTPException(404, "Device unavailable.")
    return verify


def bridge_check(key: str | None, uid: str | None = None) -> DeviceAuth:
    def verify(row: Doc) -> None:
        if key is not None:
            if (not row or row.get("removedAt") or not CREDENTIAL_PATTERN.fullmatch(key)
                    or not hmac.compare_digest(str(row.get("_keyHash", "")), sha256(key.encode()).hexdigest())):
                raise HTTPException(401, "Invalid or revoked device key.")
        else:
            owner_check(uid or "")(row)
            if not row.get("_keyHash"):
                raise HTTPException(403, "Device has been revoked.")
            if row["bridgeMode"] != "browser" and not row.get("probe"):
                raise HTTPException(403, "This physical bridge must authenticate with its device key.")
    return verify


def is_online(device: Doc) -> bool:
    return bool(device.get("_keyHash") and device.get("_measuredEpoch") == device.get("_keyEpoch")
                and device.get("lastMeasuredMs", 0) >= millis() - FRESH_MS)


def public_device(device: Doc) -> Doc:
    result = {k: deepcopy(device.get(k)) for k in ("id", "appliance", "brand", "model", "room", "bridgeMode", "probe",
              "createdAt", "capabilities", "activeAlert", "readings", "lastSeenAt", "lastPubsubAt", "lastPubsubMessageId",
              "lastMeasuredMs", "bootId", "safetyLock", "source")}
    result.update(online=is_online(device), keyActive=bool(device.get("_keyHash")))
    return result


async def list_devices(store: Store, uid: str) -> list[Doc]:
    return sorted((public_device(doc) for doc in await owner_devices(store, uid)), key=lambda row: row["createdAt"], reverse=True)


async def get_device(store: Store, uid: str, did: str) -> Doc:
    doc = await load_device(store, did)
    owner_check(uid)(doc)
    return public_device(doc)


def capabilities(data: Enrollment) -> list[str]:
    allowed = BASE_CAPABILITIES.copy()
    if data.bridgeMode == "wifi" and data.appliance in {"television", "air cooler and fans"}:
        allowed.add("POWER_CYCLE")
    if data.bridgeMode == "ir" and (data.probe or data.brand.casefold() in IR_BRANDS):
        if data.appliance in {"AC", "television", "air cooler and fans"}:
            allowed.add("IR_POWER_TOGGLE")
        if data.appliance == "AC":
            allowed.update({"IR_SET_TEMP", "IR_SET_MODE", "IR_SET_FAN_SPEED"})
        if data.appliance == "air cooler and fans":
            allowed.add("IR_SET_FAN_SPEED")
    chosen = set(data.capabilities) if data.capabilities is not None else BASE_CAPABILITIES
    if chosen - BASE_CAPABILITIES and not data.probe and not data.model:
        raise HTTPException(422, "Supply the exact model before commissioning appliance controls.")
    if chosen - allowed:
        raise HTTPException(422, "This command is unsupported for the selected appliance, brand or bridge.")
    return sorted(chosen | {"RUN_DIAGNOSTICS"})


async def enroll(store: Store, identity: Doc, data: Enrollment) -> Doc:
    did = "IOT-" + uuid4().hex
    key, digest = key_pair()
    enabled = capabilities(data)
    def create(row: Doc) -> None:
        if row:
            raise HTTPException(409, "Device identifier already used.")
        row.update(data.model_dump(exclude={"capabilities"}), id=did, ownerUid=identity["uid"], ownerEmail=identity["email"],
                   ownerName=identity.get("name", ""), createdAt=now(), _keyHash=digest, _keyEpoch=1, capabilities=enabled,
                   readings={}, activeAlert=None, _history={}, _commands={}, _seq=0, safetyLock=False)
    return {"device": public_device(await mutate_device(store, did, create)), "apiKey": key}


def cancel_pending(row: Doc) -> None:
    for command in row.get("_commands", {}).values():
        if command["status"] in ("QUEUED", "DELIVERED"):
            command.update(status="TIMEOUT", detail="Device credentials changed.", finishedAt=now())


async def credential_action(store: Store, uid: str, did: str, action: str) -> Doc:
    key, digest = key_pair() if action == "rotate" else ("", "")
    def update(row: Doc) -> None:
        owner_check(uid)(row)
        cancel_pending(row)
        row.update(_keyHash=digest, _keyEpoch=row.get("_keyEpoch", 0) + 1)
        if action == "remove":
            row.update(removedAt=now(), _history={}, readings={}, activeAlert=None, ownerEmail="", ownerName="")
    row = await mutate_device(store, did, update)
    if action == "remove":
        return {"removed": True}
    response: Doc = {"device": public_device(row)}
    if key:
        response["apiKey"] = key
    return response


def source(device: Doc) -> str:
    return "probe" if device["probe"] else "browser" if device["bridgeMode"] == "browser" else "hardware"


def apply_measurement(device: Doc, event: Doc) -> None:
    from .iot_rules import classify
    reading = event["readings"]
    if source(device) == "browser" and reading.keys() - BROWSER_READINGS:
        raise HTTPException(422, "The browser collector can report only browser measurements.")
    severity = classify(device, reading)["severity"]
    if severity == "CRITICAL_SAFETY" or reading.get("local_interlock_ok") is False:
        device["safetyLock"] = True
    elif (device.get("safetyLock") and reading.get("fault_codes") == []
          and 180 <= reading.get("voltage_v", -1) <= 260
          and (source(device) == "probe" or reading.get("local_interlock_ok") is True)):
        device["safetyLock"] = False
    device.update(readings=reading, lastSeenAt=event["receivedAt"], lastMeasuredMs=event["measuredAtMs"],
                  bootId=event["bootId"], source=event["source"], _measuredEpoch=device["_keyEpoch"])


def record_packet(device: Doc, packet: Telemetry) -> None:
    history = device["_history"]
    previous = history.get(packet.eventId)
    readings = packet.readings.model_dump(exclude_none=True)
    if previous:
        if previous["bootId"] != packet.bootId or previous["measuredAtMs"] != packet.measuredAtMs or previous["readings"] != readings:
            raise HTTPException(409, "Event ID was already used with different measurements.")
        return
    clock = millis()
    if not clock - 300_000 <= packet.measuredAtMs <= clock + 15_000:
        raise HTTPException(422, "Measurement time is outside the ingest window.")
    if packet.measuredAtMs < device.get("lastMeasuredMs", 0) or packet.measuredAtMs <= device.get("_retiredThroughMs", 0):
        raise HTTPException(409, "A newer measurement is already on this device.")
    while len(history) >= HISTORY_LIMIT:
        completed = [key for key, ev in history.items() if ev.get("deliveredAt")]
        if not completed:
            raise HTTPException(503, "Subscriber is catching up. Retry this event.")
        oldest = min(completed, key=lambda key: history[key]["sequence"])
        retired = history.pop(oldest)
        device["_retiredThroughMs"] = max(device.get("_retiredThroughMs", 0), retired["measuredAtMs"])
    device["_seq"] += 1
    event: Doc = dict(id=packet.eventId, deviceId=device["id"], measuredAtMs=packet.measuredAtMs, source=source(device),
                      bootId=packet.bootId, receivedAt=now(), sequence=device["_seq"], readings=readings)
    apply_measurement(device, event)
    history[packet.eventId] = event


async def publish_record(store: Store, did: str, event: Doc) -> str:
    if mid := event.get("messageId"):
        return str(mid)
    message_id = await iot_bus.publish(event)
    def mark(doc: Doc) -> None:
        row = doc.get("_history", {}).get(event["id"], {})
        if row:
            row.setdefault("messageId", message_id)
    await mutate_device(store, did, mark)
    return message_id


async def ingest(store: Store, auth: DeviceAuth, packet: Telemetry) -> Doc:
    def record(device: Doc) -> None:
        auth(device)
        record_packet(device, packet)
    try:
        device = await mutate_device(store, packet.deviceId, record)
    except HTTPException as exc:
        if exc.status_code != 503 or exc.detail != "Subscriber is catching up. Retry this event.":
            raise
        # A full outbox must still make progress when a bridge sends only new event IDs.
        device = await load_device(store, packet.deviceId)
        auth(device)
        unfinished = [ev for ev in device["_history"].values() if not ev.get("messageId") and not ev.get("deliveredAt")]
        for event in sorted(unfinished, key=lambda entry: entry["sequence"])[:3]:
            await publish_record(store, packet.deviceId, event)
        raise
    message_id = await publish_record(store, packet.deviceId, device["_history"][packet.eventId])
    # A prior process may have stopped after its Firestore commit but before publication.
    # Subsequent telemetry drains its unfinished events; expected duplicates use the same event ID.
    orphaned = [ev for ev in device["_history"].values() if ev["id"] != packet.eventId and not ev.get("messageId") and not ev.get("deliveredAt")]
    for ev in sorted(orphaned, key=lambda entry: entry["sequence"])[:3]:
        await publish_record(store, packet.deviceId, ev)
    return {"deviceId": packet.deviceId, "eventId": packet.eventId, "messageId": message_id}


def public_command(command: Doc) -> Doc:
    return {key: deepcopy(value) for key, value in command.items() if not key.startswith("_")}


def expire(row: Doc) -> None:
    current = millis()
    for cmd in row.get("_commands", {}).values():
        if cmd["status"] in {"QUEUED", "DELIVERED"} and current >= cmd["deadlineMs"]:
            cmd.update(status="TIMEOUT", detail="No verified execution before the deadline.", finishedAt=now())


def command_block(row: Doc, kind: str) -> str:
    """Recheck on delivery; physical bridges enforce their local interlocks again at execution."""
    from .iot_rules import classify
    if kind not in row["capabilities"]:
        return "This device has not been commissioned for that command."
    if not is_online(row):
        return "A fresh measurement from the active device is required."
    if kind == "RUN_DIAGNOSTICS":
        return ""
    reading = row["readings"]
    live_severity = classify(row, reading)["severity"]
    recorded_severity = (row.get("activeAlert") or {}).get("severity")
    if row.get("safetyLock") or "CRITICAL_SAFETY" in (live_severity, recorded_severity):
        return "A safety interlock is active. Request on-site service."
    if kind == "SOFT_RESET":
        return ""   # Restarts the collector firmware only.
    if "HIGH_FAULT" in (live_severity, recorded_severity) or reading.get("fault_codes"):
        return "Investigate the active fault before appliance control."
    if source(row) == "hardware" and not (reading.get("local_interlock_ok") is True
            and reading.get("fault_codes") == [] and 180 <= reading.get("voltage_v", -1) <= 260):
        return "A healthy voltage reading and hardware interlock clearance are required."
    if kind in {"IR_POWER_TOGGLE", "POWER_CYCLE"} and reading.get("power_state") not in {"on", "off", "standby"}:
        return "Read the appliance power state before requesting this command."
    if kind == "POWER_CYCLE" and ("power_cycle_count" not in reading or reading["power_state"] != "on"):
        return "Read an active load and the relay's completed cycle counter first."
    return ""


def trim_commands(row: Doc, preserve: str) -> None:
    commands = row["_commands"]
    while len(commands) > COMMAND_LIMIT:
        archived = [cmd for cmd in commands.values() if cmd["status"] not in {"QUEUED", "DELIVERED"} and cmd["id"] != preserve]
        if not archived:
            raise HTTPException(409, "Device command queue is full.")
        del commands[min(archived, key=lambda cmd: cmd["createdMs"])["id"]]


async def queue_command(store: Store, uid: str, did: str, kind: str, parameters: Doc, request_id: str) -> Doc:
    try:
        data = CommandRequest.model_validate({"type": kind, "parameters": parameters, "requestId": request_id})
    except ValidationError:
        raise HTTPException(422, "Invalid command or parameters.") from None
    cid = "CMD-" + sha256(f"{did}|{data.requestId}".encode()).hexdigest()[:40]
    params = data.parameters.model_dump(exclude_none=True)
    def enqueue(row: Doc) -> None:
        owner_check(uid)(row)
        expire(row)
        commands = row["_commands"]
        if existing := commands.get(cid):
            if existing["type"] != kind or existing["parameters"] != params:
                raise HTTPException(409, "Request ID already bound to a different command.")
            trim_commands(row, cid)
            return
        if reason := command_block(row, kind):
            raise HTTPException(409, reason)
        if any(cmd["status"] in {"QUEUED", "DELIVERED"} for cmd in commands.values()):
            raise HTTPException(409, "Another command is awaiting acknowledgement.")
        ts = millis()
        commands[cid] = dict(id=cid, deviceId=did, type=kind, parameters=params, status="QUEUED", source=source(row),
                             appliance=row["appliance"], brand=row["brand"], model=row["model"], bridgeMode=row["bridgeMode"],
                             createdAt=now(), createdMs=ts, deadlineMs=ts + COMMAND_TTL_MS, _keyEpoch=row["_keyEpoch"])
        trim_commands(row, cid)
    device = await mutate_device(store, did, enqueue, command_id=cid)
    return public_command(device["_commands"][cid])


async def pending_commands(store: Store, did: str, auth: DeviceAuth) -> list[Doc]:
    delivery: list[Doc] = []
    def claim(row: Doc) -> None:
        delivery.clear()  # Firestore may retry this transaction.
        auth(row)
        expire(row)
        for command in row["_commands"].values():
            if command["status"] != "QUEUED":
                continue
            reason = command_block(row, command["type"])
            if reason or command["_keyEpoch"] != row["_keyEpoch"]:
                command.update(status="TIMEOUT", detail=reason or "Credentials changed.", finishedAt=now())
                continue
            reading = row["readings"]
            command.update(status="DELIVERED", deliveredAt=now(), deliveredMs=millis(),
                           _bootBefore=row["bootId"], _powerBefore=reading.get("power_state"),
                           _cyclesBefore=reading.get("power_cycle_count"))
            delivery.append(public_command(command))
    await mutate_device(store, did, claim)
    return delivery


def verify_feedback(cmd: Doc, ack: Ack, reading: Doc) -> None:
    kind = cmd["type"]
    params = cmd["parameters"]
    if ack.measuredAtMs < cmd["deliveredMs"] - 1000:
        raise HTTPException(422, "A fresh post-command measurement is required.")
    if kind == "SOFT_RESET" and (ack.bootId == cmd["_bootBefore"] or "uptime_s" not in reading):
        raise HTTPException(422, "Reset requires a new boot ID and measured uptime.")
    expected = {"IR_SET_TEMP": ("setpoint_c", "temperature_c"), "IR_SET_MODE": ("mode", "mode"),
                "IR_SET_FAN_SPEED": ("fan_speed", "fan_speed")}.get(kind)
    if expected and reading.get(expected[0]) != params[expected[1]]:
        raise HTTPException(422, "Read back the requested setting before acknowledgement.")
    if kind == "IR_POWER_TOGGLE":
        before, after = cmd["_powerBefore"], reading.get("power_state")
        if after not in {"on", "off", "standby"} or (before == "on") == (after == "on"):
            raise HTTPException(422, "The receiver must confirm a changed power state.")
    if kind == "POWER_CYCLE" and not (reading.get("power_state") == "on"
            and reading.get("power_cycle_count", -1) == cmd["_cyclesBefore"] + 1):
        raise HTTPException(422, "The relay must confirm one completed cycle and restored power.")


async def acknowledge(store: Store, did: str, cid: str, auth: DeviceAuth, ack: Ack) -> Doc:
    event_id = "ack-" + sha256(cid.encode()).hexdigest()
    packet = Telemetry(deviceId=did, eventId=event_id, bootId=ack.bootId, measuredAtMs=ack.measuredAtMs, readings=ack.readings)
    reading = ack.readings.model_dump(exclude_none=True)
    def confirm(row: Doc) -> None:
        auth(row)
        command = row.get("_commands", {}).get(cid)
        if not command:
            raise HTTPException(404, "Unknown command.")
        trim_commands(row, cid)
        if command["status"] == "EXECUTED":
            if (command["executionId"], command["bootId"], command["measuredAtMs"], command["readings"]) != (
                    ack.executionId, ack.bootId, ack.measuredAtMs, reading):
                raise HTTPException(409, "Execution was already acknowledged differently.")
            return
        expire(row)
        if command["status"] == "TIMEOUT":
            return
        if command["status"] != "DELIVERED" or command["_keyEpoch"] != row["_keyEpoch"]:
            raise HTTPException(409, "This command has not been delivered to the current bridge.")
        verify_feedback(command, ack, reading)
        record_packet(row, packet)
        command.update(status="EXECUTED", finishedAt=now(), roundTripMs=max(0, millis() - command["createdMs"]),
                       bootId=ack.bootId, measuredAtMs=ack.measuredAtMs, executionId=ack.executionId, readings=reading)
    device = await mutate_device(store, did, confirm, command_id=cid)
    command = device["_commands"][cid]
    if command["status"] != "EXECUTED":
        raise HTTPException(409, "The command expired before verified execution.")
    if event := device["_history"].get(event_id):
        await publish_record(store, did, event)
    return public_command(command)


async def detail(store: Store, uid: str, did: str) -> Doc:
    def refresh(row: Doc) -> None:
        owner_check(uid)(row)
        expire(row)
    device = await mutate_device(store, did, refresh)
    return {"device": public_device(device),
            "commands": [public_command(cmd) for cmd in sorted(device["_commands"].values(), key=lambda cmd: cmd["createdMs"], reverse=True)],
            "readings": sorted(device["_history"].values(), key=lambda ev: ev["sequence"], reverse=True)}


async def wait_for_command(store: Store, uid: str, did: str, cid: str, timeout: float = 12.0) -> Doc:
    end = time.monotonic() + max(0.0, min(timeout, 40.0))
    def refresh(row: Doc) -> None:
        owner_check(uid)(row)
        if cid not in row["_commands"]:
            raise HTTPException(404, "Unknown command.")
        expire(row)
        trim_commands(row, cid)
    while True:
        device = await mutate_device(store, did, refresh, command_id=cid)
        result = public_command(device["_commands"][cid])
        remaining = end - time.monotonic()
        if result["status"] not in {"QUEUED", "DELIVERED"} or remaining <= 0:
            return result
        await asyncio.sleep(min(.4, remaining))


async def process_delivery(desk: "Desk", did: str, eid: str, mid: str) -> None:
    from .iot_alerts import process_event
    from .customer_auth import read
    from .iot_store import DEVICES
    device = await read(desk.store, DEVICES, did)
    event = device.get("_history", {}).get(eid)
    if not event or event.get("deliveredAt") or device.get("removedAt"):
        return
    await process_event(desk, device, event)
    def finish(row: Doc) -> None:
        original = row.get("_history", {}).get(eid)
        if original and not original.get("deliveredAt"):
            original.update(deliveredAt=now(), processedMessageId=mid)
            if original["sequence"] >= row.get("_lastPushSeq", 0):
                row.update(lastPubsubAt=original["deliveredAt"], lastPubsubMessageId=mid, _lastPushSeq=original["sequence"])
    await mutate_device(desk.store, did, finish)
