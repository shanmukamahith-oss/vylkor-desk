"""Provider receipts and customer-owned Firestore resources."""
from __future__ import annotations

import os
from urllib.parse import quote

from vylkor_mcp import ToolError
from vylkor_mcp.common import fingerprint, public_ref

from .storage import Doc, Store, now

ROUTES = {
    "SAFETY_HAZARD": ("Safety & Field Emergency Supervisor", "critical"),
    "HIGH_VALUE_REFUND": ("Billing & Refund Supervisor", "high"),
    "CUSTOMER_ANGER": ("Frontline Escalation Supervisor", "high"),
    "MANUAL_REQUEST": ("Frontline Escalation Supervisor", "high"),
    "TECHNICAL_SPECIALIST": ("Technical Specialist Priority Desk", "high"),
}
REASON = {"safety": "SAFETY_HAZARD", "refund": "HIGH_VALUE_REFUND", "anger": "CUSTOMER_ANGER", "manual": "MANUAL_REQUEST"}
CHANNELS = {"pairing": "Zendesk verified caller", "document": "Google Docs", "ticket": "Firestore ticketing", "gmail": "Gmail", "customer_email": "Gmail customer confirmation", "ledger": "Google Sheets", "calendar": "Google Calendar", "zendesk": "Zendesk Support"}


def active_priority_followup(doc: Doc) -> bool:
    """The customer is still with the automated agent while staff follow up separately."""
    return bool(doc.get("status") in {"escalated", "supervisor"}
                and (doc.get("escalation") or {}).get("contactMode") == "priority_follow_up"
                and not doc.get("_customerWorkflowEnded") and not doc.get("_phoneEnded")
                and doc.get("agent_state") not in {"MUTING_FOR_HUMAN", "INACTIVE_HUMAN_CONFERENCE"})


def is_connected(doc: Doc) -> bool:
    return bool(doc["mode"] == "live" and os.getenv("VYLKOR_CONNECTORS") == "live")


def console_url(collection: str, resource_id: str) -> str | None:
    project = os.getenv("GOOGLE_CLOUD_PROJECT")
    if not project:
        return None
    database = os.getenv("FIRESTORE_DATABASE", "(default)")
    return (f"https://console.cloud.google.com/firestore/databases/{quote(database, safe='')}/data/panel/"
            f"{quote(collection, safe='')}/{quote(resource_id, safe='')}?project={quote(project, safe='')}")


def handoff_phrase(doc: Doc, record: Doc, accepted: bool | None) -> str:
    if record.get("priority") == "urgent":
        return f"HIGH PRIORITY · URGENT · {record['reference']} · {record['route']}"
    language = doc.get("dialect", "AUTO")
    if language == "AUTO":
        sample = " ".join(t["text"] for t in doc.get("transcript", [])[-4:]).casefold()
        if any(w in sample for w in ("chahiye", "mera ", "kar raha", "bhejo", "mujhe", "रिफंड", "चाहिए")):
            language = "HINGLISH"
        elif any(w in sample for w in ("venum", "enakku", "illa", "வேண்டும்", "எனக்கு")):
            language = "TANGLISH"
    ref, team = record["reference"], record["route"]
    if language in {"HINDI", "HINGLISH"}:
        greeting = f"Aapko jo pareshaani hui uske liye afsos hai. Aapka case {team} ke paas hai, aur reference {ref} hai."
        delivery = " Gmail ne supervisor ka alert accept kiya hai." if accepted else " Email ki pushti abhi nahi hui hai."
    elif language in {"TAMIL", "TANGLISH"}:
        greeting = f"Ungalukku siramam erpattadharku varundhugiren. {team} unga case-ai paarpaanga, unga reference {ref}."
        delivery = " Supervisor alert-ai Gmail accept seidhadhu." if accepted else " Email anuppiyadhu innum urudhi aagala."
    else:
        greeting = f"I’m sorry for the trouble. I’ve routed your case to the {team} under reference {ref}."
        delivery = " Gmail accepted the supervisor alert." if accepted else " The supervisor’s email alert is pending confirmation."
    return greeting + (delivery if accepted is not None else "")


def attach_escalation(doc: Doc, reason: str | None = None, callback: bool = False) -> Doc:
    routes = [REASON[r["kind"]] for r in doc["risks"] if r["kind"] in REASON]
    choices = set(routes) | ({reason} if reason else set())
    selected = next((r for r in ROUTES if r in choices), "MANUAL_REQUEST")
    record = doc.get("escalation")
    if not record:
        stamp = now()
        ref = "ESC-" + fingerprint(doc["id"], "escalation")[:12].upper()
        route, severity = ROUTES[selected]
        record = {"id": ref, "reference": ref, "sessionId": doc["id"], "customerUid": doc.get("customerUid",""), "mode": doc["mode"],
                  "reason": selected, "route": route, "severity": severity, "status": "waiting",
                  "createdAt": stamp, "updatedAt": stamp, "dispatches": [],
                  "confirmation": f"Your escalation reference is {ref}. Assigned to {route}.",
                  "callbackRequested": callback, "routingStatus": "pending",
                  "storage": doc.get("_storage", "unknown")}
        if doc.get("sourceChannel") == "google-cx":
            record.update(sourceChannel="google-cx", callerConnected=True)
        doc["escalation"] = record
        record["confirmation"] = handoff_phrase(doc, record, None)
    elif list(ROUTES).index(selected) < list(ROUTES).index(record["reason"]):
        route, severity = ROUTES[selected]
        record.update(reason=selected, route=route, severity=severity, routingStatus="pending", alertAccepted=False, customerAlertAccepted=False, updatedAt=now())
        record["confirmation"] = handoff_phrase(doc, record, None)
    record.update(priority="urgent", contactMode="priority_follow_up")
    record["confirmation"] = handoff_phrase(doc, record, record.get("alertAccepted"))
    # Keep private conversation details in the authorized staff case and its emails.
    caller_notes = [str(t["text"]) for t in doc["transcript"] if t["speaker"] == "caller"]
    record["summary"] = " · ".join(caller_notes)[-6000:]
    if callback and not record.get("callbackRequested"):
        record.update(callbackRequested=True, updatedAt=now(), routingStatus="pending")
    if doc["mode"] == "live":
        key = "escalation/" + record["reason"]
        if not any(a.get("requestKey") == key for a in doc["actions"]):
            doc["actions"].append({"id": fingerprint(doc["id"], key)[:24], "tool": "escalate_to_supervisor", "provider": "Supervisor routing",
                "label": "Route urgent follow-up", "status": "Running", "success": False, "mode": "live", "time": now(),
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
    result["confirmation"] = confirmation
    return result


async def durable_resource(store: Store, name: str, args: Doc, sid: str, customer: str) -> Doc:
    if store.name != "firestore" or not customer:
        raise ToolError("A signed-in customer and Firestore are required to manage a ticket.")
    appliance = args.get("appliance", "Appliance")
    key = "VKT-" + fingerprint(sid, "case")[:14].upper()
    if args.get("ticketId", key) != key:
        raise ToolError("Ticket is outside this call.")
    def ticket(doc: Doc) -> None:
        if not doc:
            if name != "create_ticket":
                raise ToolError("No ticket exists for this call.")
            doc.update(ticketId=key, sessionId=sid, customerUid=customer, reference=public_ref(sid), appliance=appliance,
                       issue=args["issue"], state="open", createdAt=now(), updatedAt=now(), notes=[])
        if doc.get("customerUid") != customer or doc.get("sessionId") != sid:
            raise ToolError("Ticket ownership verification failed.")
        if name == "update_ticket":
            note_id = "N-" + fingerprint(sid, "note", {"note": args["note"]})[:12]
            if not any(n["id"] == note_id for n in doc["notes"]):
                doc["notes"].append({"id": note_id, "text": args["note"], "time": now()})
                doc.update(updatedAt=now(), latestUpdate=args["note"])
    doc = await store.resource("tickets", key, ticket)
    if doc.get("sessionId") != sid:
        raise ToolError("Firestore ticket readback did not match the call.")
    updated = {"noteId": doc["notes"][-1]["id"]} if name == "update_ticket" else {}
    return {"ticketId": key, "state": doc["state"], **updated, "provider": "Firestore ticketing",
            "sourceMode": "firestore-ticket", "proofAccess": "owner", "url": console_url("tickets", key)}


def safe_failure(exc: BaseException, live: bool) -> str:
    return str(exc)[:400] if isinstance(exc, (ToolError, ValueError)) or not live else "Provider outcome requires reconciliation."
