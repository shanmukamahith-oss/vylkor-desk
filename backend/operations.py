"""Provider receipts and Firestore-backed prototype resources."""
from __future__ import annotations

import copy
import os
from urllib.parse import quote

from vylkor_mcp import ToolError
from vylkor_mcp.common import fingerprint, public_ref
from vylkor_mcp.sandbox import SENSORS

from .storage import Doc, Store, now

ROUTES = {
    "SAFETY_HAZARD": ("Safety & Field Emergency Supervisor", "critical"),
    "HIGH_VALUE_REFUND": ("Billing & Refund Approval Supervisor", "high"),
    "CUSTOMER_ANGER": ("Frontline Escalation Supervisor", "high"),
    "MANUAL_REQUEST": ("Frontline Escalation Supervisor", "normal"),
}
REASON = {"safety": "SAFETY_HAZARD", "refund": "HIGH_VALUE_REFUND", "anger": "CUSTOMER_ANGER", "manual": "MANUAL_REQUEST"}
CHANNELS = {"gmail": "Gmail", "ledger": "Google Sheets", "zendesk": "Zendesk", "calendar": "Google Calendar"}


def is_connected(doc: Doc) -> bool:
    return bool(doc["mode"] == "live" and os.getenv("VYLKOR_CONNECTORS") == "live")


def zendesk_configured() -> bool:
    return bool(os.getenv("ZENDESK_SUBDOMAIN") and (os.getenv("ZENDESK_OAUTH_TOKEN") or
                (os.getenv("ZENDESK_EMAIL") and os.getenv("ZENDESK_API_TOKEN"))))


def console_url(collection: str, resource_id: str) -> str | None:
    project = os.getenv("GOOGLE_CLOUD_PROJECT")
    if not project:
        return None
    database = os.getenv("FIRESTORE_DATABASE", "(default)")
    return (f"https://console.cloud.google.com/firestore/databases/{quote(database, safe='')}/data/panel/"
            f"{quote(collection, safe='')}/{quote(resource_id, safe='')}?project={quote(project, safe='')}")


def handoff_phrase(doc: Doc, record: Doc, accepted: bool | None) -> str:
    language = doc.get("dialect", "AUTO")
    if language == "AUTO":
        sample = " ".join(t["text"] for t in doc.get("transcript", [])[-4:]).casefold()
        if any(w in sample for w in ("chahiye", "mera ", "kar raha", "bhejo", "mujhe", "रिफंड", "चाहिए")):
            language = "HINGLISH"
        elif any(w in sample for w in ("venum", "enakku", "illa", "வேண்டும்", "எனக்கு")):
            language = "TANGLISH"
    ref, team = record["reference"], record["route"]
    if language in {"HINDI", "HINGLISH"}:
        greeting = f"Aapka escalation reference {ref} hai. {team} ko case assign hua hai. Main line par hoon."
        delivery = " Gmail ne supervisor ka alert accept kiya hai." if accepted else " Email ki pushti abhi nahi hui hai."
    elif language in {"TAMIL", "TANGLISH"}:
        greeting = f"Ungal escalation reference {ref}. {team} unga case-ai paarpaanga. Naan line-la irukken."
        delivery = " Supervisor alert-ai Gmail accept seidhadhu." if accepted else " Email anuppiyadhu innum urudhi aagala."
    else:
        greeting = f"Your escalation reference is {ref}. Assigned to {team}. I am staying on the call."
        delivery = " Gmail accepted the supervisor alert." if accepted else " The supervisor email is unverified."
    return ("Sandbox simulation. " if doc["mode"] == "sandbox" else "") + greeting + (delivery if accepted is not None else "")


def attach_escalation(doc: Doc, reason: str | None = None, callback: bool = False) -> Doc:
    routes = [REASON[r["kind"]] for r in doc["risks"] if r["kind"] in REASON]
    choices = set(routes) | ({reason} if reason else set())
    selected = next((r for r in ROUTES if r in choices), "MANUAL_REQUEST")
    record = doc.get("escalation")
    if not record:
        stamp = now()
        ref = "ESC-" + fingerprint(doc["id"], "escalation")[:12].upper()
        route, severity = ROUTES[selected]
        record = {"id": ref, "reference": ref, "sessionId": doc["id"], "mode": doc["mode"],
                  "reason": selected, "route": route, "severity": severity, "status": "waiting",
                  "createdAt": stamp, "updatedAt": stamp, "dispatches": [],
                  "confirmation": f"Your escalation reference is {ref}. Assigned to {route}.",
                  "callbackRequested": callback, "routingStatus": "pending",
                  "storage": doc.get("_storage", "unknown")}
        doc["escalation"] = record
        record["confirmation"] = handoff_phrase(doc, record, None)
    elif list(ROUTES).index(selected) < list(ROUTES).index(record["reason"]):
        route, severity = ROUTES[selected]
        record.update(reason=selected, route=route, severity=severity, routingStatus="pending", alertAccepted=False, updatedAt=now())
        record["confirmation"] = handoff_phrase(doc, record, None)
    if callback and not record.get("callbackRequested"):
        record.update(callbackRequested=True, updatedAt=now(), routingStatus="pending")
    if doc["mode"] == "live":
        key = "escalation/" + record["reason"]
        if not any(a.get("requestKey") == key for a in doc["actions"]):
            doc["actions"].append({"id": fingerprint(doc["id"], key)[:24], "tool": "escalate_to_supervisor", "provider": "Supervisor routing",
                "label": "Route warm handoff", "status": "Running", "success": False, "mode": "live", "time": now(),
                "requestKey": key, "payload": {"arguments": {"reason": record["reason"]}}})
    if doc["status"] not in {"supervisor", "resolved"}:
        doc["status"] = "escalated"
    return record


def normalized(name: str, raw: Doc, mode: str, provider: str) -> Doc:
    raw = {k: v for k, v in raw.items() if k not in {"recipient", "calendar"}} if mode == "live" else raw
    source = (raw.get("sources") or [{}])[0]
    external = next((raw[k] for k in ("externalId", "messageId", "eventId", "noteId", "rowId", "updatedRange",
                    "documentId", "presentationId", "operationId", "deviceId", "ticketId", "reference") if raw.get(k)), source.get("id"))
    if not external:
        raise ToolError("Provider returned no verifiable external ID.")
    url = raw.get("proofUrl") or raw.get("url") or raw.get("htmlLink") or source.get("url")
    access = raw.get("proofAccess", "owner" if url else "none")
    stamp = now()
    compact = {k: v for k, v in raw.items() if k not in {"data", "provider", "mode", "timestamp", "steps"}}
    compact["proofAccess"] = access
    result: Doc = {**raw, "name": name, "mode": mode, "provider": raw.get("provider") or provider, "success": True,
                   "status": "success", "externalId": str(external), "proofUrl": url,
                   "timestamp": stamp, "data": compact}
    if source.get("excerpt"):
        confirmation = f"{source['title']}: {source['excerpt']}"
    elif raw.get("confirmation"):
        confirmation = raw["confirmation"]
    elif name == "check_appliance_sensors":
        confirmation = f"Read {external} from {result['provider']}. " + ", ".join(f"{k}: {v}" for k, v in raw.get("sensors", {}).items())
    elif name == "book_dispatch":
        confirmation = f"Technician visit booked for {raw.get('slot')} (India time). Event ID {external}."
    elif name in {"send_receipt", "gmail"}:
        confirmation = f"Gmail accepted message {external}."
    else:
        confirmation = f"{result['provider']} verified {name.replace('_', ' ')}. Reference {external}."
    result["confirmation"] = ("Sandbox simulation. " if mode == "sandbox" and not confirmation.startswith("Sandbox simulation.") else "") + confirmation
    return result


async def durable_resource(store: Store, name: str, args: Doc, sid: str) -> Doc:
    if store.name != "firestore":
        raise ToolError("Live device and ticket state requires Firestore.")
    appliance = args.get("appliance", "AC")
    if name in {"check_appliance_sensors", "soft_reset_appliance"}:
        key = "desk-" + appliance.lower().replace(" ", "-")
        operation = "RST-" + fingerprint(sid, "reset", {"appliance": appliance})[:16]
        def mutate(device: Doc) -> None:
            if not device:
                device.update(deviceId=key, appliance=appliance, sensors=copy.deepcopy(SENSORS[appliance][0]),
                              resetCount=0, updatedAt=now())
            if name == "soft_reset_appliance" and device.get("lastResetOperationId") != operation:
                device.update(sensors=copy.deepcopy(SENSORS[appliance][1]), resetCount=device["resetCount"] + 1,
                              lastResetOperationId=operation, updatedAt=now())
        doc = await store.resource("vylkor_devices", key, mutate)
        if doc.get("deviceId") != key or (name == "soft_reset_appliance" and doc.get("lastResetOperationId") != operation):
            raise ToolError(f"Device {key} could not verify this operation.")
        return {**doc, **({"operationId": operation, "resetVerified": True} if name == "soft_reset_appliance" else {}),
                "provider": "LIVE GCP FIRESTORE", "sourceMode": "firestore-device-state", "physicalTelemetry": False,
                "proofAccess": "owner", "url": console_url("vylkor_devices", key)}
    key = "VKT-" + fingerprint(sid, "case")[:14].upper()
    if args.get("ticketId", key) != key:
        raise ToolError("Ticket is outside this call.")
    def ticket(doc: Doc) -> None:
        if not doc:
            if name != "create_ticket":
                raise ToolError("No ticket exists for this call.")
            doc.update(ticketId=key, sessionId=sid, reference=public_ref(sid), appliance=appliance,
                       issue=args["issue"], state="open", createdAt=now(), notes=[])
        if name == "update_ticket":
            note_id = "N-" + fingerprint(sid, "note", {"note": args["note"]})[:12]
            if not any(n["id"] == note_id for n in doc["notes"]):
                doc["notes"].append({"id": note_id, "text": args["note"], "time": now()})
    doc = await store.resource("vylkor_tickets", key, ticket)
    if doc.get("sessionId") != sid:
        raise ToolError("Firestore ticket readback did not match the call.")
    updated = {"noteId": doc["notes"][-1]["id"]} if name == "update_ticket" else {}
    return {"ticketId": key, "state": doc["state"], **updated, "provider": "Firestore ticketing",
            "sourceMode": "firestore-ticket", "proofAccess": "owner", "url": console_url("vylkor_tickets", key)}


def safe_failure(exc: BaseException, live: bool) -> str:
    return str(exc)[:400] if isinstance(exc, (ToolError, ValueError)) or not live else "Provider outcome requires reconciliation."
