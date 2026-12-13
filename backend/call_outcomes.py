"""Verified support artifacts for a completed conversation or an explicit handoff."""
from __future__ import annotations

from vylkor_mcp.common import ToolError, fingerprint, public_ref
from .storage import Doc, Store, now


def final_case(doc: Doc) -> Doc:
    tid = "VKT-" + fingerprint(doc["id"], "case")[:14].upper()
    return {"reference": tid, "sessionId": doc["id"], "reason": "SERVICE_COMPLETE",
            "route": "Customer Service", "createdAt": now(), "updatedAt": now(), "severity": "normal",
            "routingStatus": "pending", "dispatches": [], "status": "completed",
            "outcome": "First-contact fix" if doc.get("_fixed") else "Service call completed"}


def public_outcome(case: Doc) -> str:
    if case["reason"] == "SERVICE_COMPLETE":
        return str(case["outcome"])
    if case.get("priority") == "urgent":
        return "HIGH PRIORITY / URGENT · " + str(case["route"]) + " · " + str(case["reference"])
    return "Technical specialist handoff requested" if case["reason"] == "TECHNICAL_SPECIALIST" else "Supervisor review requested"


def service_ticket_id(session_id: str, case: Doc) -> str:
    return "VKT-" + fingerprint(session_id, "technical-handoff" if case.get("independent") else "case")[:14].upper()


async def upsert_service_ticket(store: Store, context: Doc, case: Doc) -> Doc:
    sid = context["id"]
    key = service_ticket_id(sid, case)
    owner = context.get("customerUid", "")
    def update(row: Doc) -> None:
        if (row and row.get("sessionId") == sid and row.get("customerUid") == "" and owner
                and context.get("sourceChannel") == "google-cx" and case.get("pairedAfterCreation") and verified_profile(context)):
            row["customerUid"] = owner
        if row and (row.get("sessionId") != sid or row.get("customerUid") != owner):
            raise ToolError("Service ticket ownership differs from the caller.")
        if not row:
            row.update(ticketId=key, customerUid=owner, sessionId=sid, reference=public_ref(sid),
                       appliance=(context.get("serviceMenu") or {}).get("appliance") or "Appliance",
                       createdAt=now(), notes=[], state="open", issue=public_outcome(case))
        row.update(updatedAt=now(), latestUpdate=public_outcome(case))
        if case["reason"] == "SERVICE_COMPLETE":
            if context.get("_fixed"):
                row["state"] = "resolved"
        else:
            row.update(queue=case["route"], priority=case.get("priority", case["severity"]), escalationReference=case["reference"])
    record = await store.resource("tickets", key, update)
    if record.get("ticketId") != key or record.get("sessionId") != sid:
        raise ToolError("Service ticket readback needs review.")
    return {"ticketId": key, "state": record["state"], **{k:record[k] for k in ("zendeskTicketId","zendeskTenant","zendeskExternalId") if record.get(k)}}


def verified_profile(doc: Doc) -> bool:
    profile = doc.get("customerProfile") or {}
    return bool(doc.get("customerUid") and profile.get("uid") == doc["customerUid"] and profile.get("email"))


def final_email_due(doc: Doc, case: Doc) -> bool:
    if case.get("contactMode") == "priority_follow_up":
        return verified_profile(doc) and not any(r["name"] == "customer_email" and r["reason"] == case["reason"] and r.get("success")
                                                 for r in case["dispatches"])
    key = case["reference"] + "/" + case["reason"]
    if doc.get("_finalMailClaim") not in {None, key}:
        return False
    previous = doc.get("finalConfirmation") or {}
    if previous.get("status") == "accepted":
        return False
    if case["reason"] == "SERVICE_COMPLETE":
        return True
    forward = doc.get("forwarding") or {}
    if forward:
        return bool(forward["queue"] == case["route"])
    return bool(doc.get("_customerWorkflowEnded") or doc.get("_phoneEnded") or doc["status"] == "resolved")
