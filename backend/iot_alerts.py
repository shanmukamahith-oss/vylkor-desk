"""Classify authenticated deliveries and persist one notification per device/fault episode."""
from __future__ import annotations

import secrets
from hashlib import sha256
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from google.api_core.exceptions import AlreadyExists

from . import field_mail
from .field_data import doc_read, effect
from .iot_rules import classify, clears_alert
from .iot_store import mutate_device
from .operations import attach_escalation
from .storage import Doc, MemoryStore, Store, now

if TYPE_CHECKING:
    from .service import Desk

COLLECTION = "iot_alerts"
COOLDOWN_MS = 30 * 60_000
LEVEL = {"HEALTHY": 0, "WARNING": 1, "HIGH_FAULT": 2, "CRITICAL_SAFETY": 3}
MEASUREMENTS = (("power_watts", "Power", "W"), ("voltage_v", "Supply", "V"),
                ("coil_temp_c", "Coil", "°C"), ("ambient_temp_c", "Ambient", "°C"),
                ("compressor_current_a", "Compressor current", "A"), ("refrigerant_pressure_psi", "Pressure", "psi"),
                ("wifi_rssi_dbm", "Wi-Fi", "dBm"))


def readings_text(readings: Doc) -> str:
    values = [f"{label} {readings[key]:g} {unit}" for key, label, unit in MEASUREMENTS if key in readings]
    if readings.get("fault_codes"):
        values.append("Fault " + ", ".join(readings["fault_codes"]))
    return " · ".join(values)


def record_fault(device: Doc, event: Doc, result: Doc) -> None:
    if device.get("removedAt") or not (persisted := device.get("_history", {}).get(event["id"])):
        return
    if "faultProcessed" in persisted:
        return
    recorded = event["measuredAtMs"]
    alert = {**result, "diagnosis": result["summary"], "source": event["source"], "readings": event["readings"],
             "observedAt": event["receivedAt"], "eventId": event["id"], "deviceId": device["id"]}
    if LEVEL[result["severity"]] >= LEVEL["HIGH_FAULT"]:
        anchors = device.setdefault("_faultEpisodes", {})
        anchor = anchors.get(result["code"], {})
        if abs(recorded - anchor.get("firstMs", 0)) > COOLDOWN_MS or not anchor:
            key = sha256(f"{device['id']}|{result['code']}|{event['id']}".encode()).hexdigest()[:32]
            anchor = {"firstMs": recorded, "id": key, "alert": alert}
            if recorded >= anchors.get(result["code"], {}).get("firstMs", 0):
                anchors[result["code"]] = anchor
        persisted["faultEpisode"] = anchor
        alert = {**alert, "alertId": anchor["id"]}
    persisted["faultProcessed"] = True
    if event["sequence"] <= device.get("_classifiedSeq", 0):
        return
    device["_classifiedSeq"] = event["sequence"]
    previous = device.get("activeAlert") or {}
    if (previous and LEVEL[result["severity"]] < LEVEL[previous["severity"]]
            and not clears_alert(device, event["readings"], previous)):
        return
    device["activeAlert"] = alert if result["severity"] != "HEALTHY" else None


async def send_alert_mail(store: Store, aid: str, binding: Doc | None = None) -> Doc:
    row = await doc_read(store, COLLECTION, aid)
    link = ("Talk to Vylkor About This Alert", field_mail.portal() + "/?" + urlencode({"deviceAlert": row["deviceId"]}) + "#desk")
    alert = row["alert"]
    async def send() -> Doc:
        fields = [("Appliance", row["label"]), ("Source", row["sourceLabel"]), ("Observed (UTC)", alert["observedAt"]),
                  ("Sensor readings", readings_text(alert["readings"])), ("Next step", alert["advice"])]
        title = "Proactive Appliance Alert · " + row["label"]
        if alert["source"] == "probe":
            title = "[Vylkor probe] " + title
        return await field_mail.send(row["email"], title, "iot-" + aid, alert["summary"], fields, [link], primary=link,
                                     binding=binding, optional_thread=True)
    return await effect(store, COLLECTION, aid, "customerMail", send)


async def route_safety(desk: Desk, aid: str, row: Doc) -> Doc:
    from .service import new_call_document
    store = desk.store
    sid = sha256(("iot-safety|" + aid).encode()).hexdigest()[:32]
    profile = await doc_read(store, "users", row["ownerUid"])
    profile.update(uid=row["ownerUid"], email=row["email"])
    profile.setdefault("name", row.get("ownerName") or "Device owner")
    context = new_call_document(sid, "AUTO", profile, [], store.name, secrets.token_urlsafe(32))
    context.update(sourceChannel="iot", _iotAlertId=aid)
    # Firestore create has an existence precondition. A retried delivery must keep the original case.
    if not isinstance(store, MemoryStore) or sid not in store.docs:
        try:
            await store.create(context)
        except AlreadyExists:
            pass
    def attach(doc: Doc) -> None:
        if doc.get("escalation"):
            return
        case = attach_escalation(doc, "SAFETY_HAZARD")
        alert = row["alert"]
        case.update(sourceChannel="iot", callerConnected=False, deviceId=row["deviceId"], iotAlertId=aid,
                    summary=" · ".join([row["sourceLabel"], row["label"], readings_text(alert["readings"]), alert["summary"], alert["advice"]]))
    await store.update(sid, attach)
    context = await desk._dispatch_routes(sid)
    case = context["escalation"]
    return {"sessionId": sid, "reference": case["reference"], "routingStatus": case.get("routingStatus"),
            "customerGmailAccepted": bool(case.get("customerAlertAccepted")), "staffGmailAccepted": bool(case.get("alertAccepted"))}


async def process_event(desk: Desk, device: Doc, event: Doc) -> None:
    def project(doc: Doc) -> None:
        # Push delivery may be reordered. Project earlier persisted measurements before a newer sparse packet.
        pending = (row for row in doc.get("_history", {}).values()
                   if not row.get("faultProcessed") and row["sequence"] <= event["sequence"])
        for row in sorted(pending, key=lambda item: item["sequence"]):
            record_fault(doc, row, classify(doc, row["readings"]))
    updated = await mutate_device(desk.store, device["id"], project)
    anchor = updated.get("_history", {}).get(event["id"], {}).get("faultEpisode")
    if not anchor or updated.get("removedAt"):
        return
    aid = anchor["id"]
    def initialize(doc: Doc) -> None:
        if not doc:
            doc.update(id=aid, ownerUid=updated["ownerUid"], email=updated["ownerEmail"], ownerName=updated.get("ownerName", ""),
                       deviceId=updated["id"], label=" ".join(updated[k] for k in ("room", "brand", "appliance") if updated.get(k)),
                       createdAt=now(), alert=anchor["alert"], sourceLabel="Judge probe · sample measurements"
                       if updated.get("probe") else "Paired appliance bridge")
    row = await desk.store.resource(COLLECTION, aid, initialize)
    if row["alert"]["severity"] == "CRITICAL_SAFETY":
        route = await route_safety(desk, aid, row)
        await desk.store.resource(COLLECTION, aid, lambda doc: doc.update(escalation=route))
    else:
        await send_alert_mail(desk.store, aid)
