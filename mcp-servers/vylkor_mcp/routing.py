"""Dispatch supervisor notifications to operator-configured destinations."""
import base64
from datetime import datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
import os
from urllib.parse import quote

from .common import IST, ToolError, configured, fingerprint
from .http import path_id, required_id, resource_id
from .live import CALENDAR, LiveTools
from .schema import JSON
from .zendesk import Zendesk


async def dispatch(provider: LiveTools, channel: str, case: JSON, context: JSON) -> JSON:
    ref, reason = case["reference"], case["reason"]
    if channel == "zendesk":
        return await Zendesk(provider.gateway.client).escalate(case, context)
    if channel == "ledger":
        title = os.getenv("GOOGLE_ESCALATION_SHEET_NAME", "Escalations")
        return await provider.write_row(required_id("GOOGLE_SHEET_ID"), f"'{title}'!A:D",
                                        [ref, case["route"], "ESCALATED", case["createdAt"]], highlight=True)
    if channel == "gmail":
        addr = os.getenv("GOOGLE_SUPERVISOR_EMAIL_" + reason) or configured("GOOGLE_SUPERVISOR_EMAIL")
        destination = Address(addr_spec=addr)
        if not destination.username or not destination.domain:
            raise ToolError("Configure one valid supervisor email address.")
        link = configured("PUBLIC_BASE_URL").rstrip("/") + "/?escalation=" + quote(ref)
        message = EmailMessage()
        message["To"] = destination
        message["Cc"] = "shanmukamahith@gmail.com"
        message["Subject"] = f"[Urgent] Vylkor warm handoff · {ref}"
        message["Importance"] = "high"
        message["X-Priority"] = "1"
        message["Message-ID"] = f"<{fingerprint(provider.session, 'supervisor-alert')}@vylkor.invalid>"
        actions = [f"{a['tool']}: {a['status']}" for a in context.get("actions", [])[-10:]]
        turns = [f"{t['speaker']}: {t['text'][:500]}" for t in context.get("transcript", [])[-6:]]
        customer = context.get("customerProfile", {}).get("name")
        message.set_content("\n".join([f"Case: {ref}", f"Severity: {case['severity']}", f"Trigger: {reason}",
            f"Team: {case['route']}", f"Customer: {customer or 'Details not supplied'}",
            "Recent transcript:", *turns, "Executed actions:", *actions, "Open the private supervisor console:", link]))
        receipt = await provider.gateway.workspace("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            body={"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()})
        return {"messageId": resource_id(receipt, "id"), "delivery": "accepted-by-gmail", "priority": "high",
                "proofAccess": "owner", "url": "https://mail.google.com/mail/u/0/#all/" + path_id(str(receipt.get("threadId") or resource_id(receipt, "id")))}
    if channel == "calendar":
        calendar = os.getenv("GOOGLE_ESCALATION_CALENDAR_ID") or configured("GOOGLE_CALENDAR_ID")
        eid = "ec" + fingerprint(provider.session, "callback")[:28]
        start = datetime.now(IST).replace(microsecond=0) + timedelta(minutes=15)
        events = f"{CALENDAR}/calendars/{path_id(calendar)}/events"
        await provider.gateway.workspace("POST", events, body={"id": eid, "summary": f"Supervisor callback · {ref}",
            "start": {"dateTime": start.isoformat()}, "end": {"dateTime": (start + timedelta(minutes=15)).isoformat()},
            "extendedProperties": {"private": {"vylkorCase": ref}}}, params={"sendUpdates": "none"})
        read = await provider.gateway.workspace("GET", events + "/" + eid)
        if read.get("id") != eid or read.get("status") != "confirmed" or read.get("extendedProperties", {}).get("private", {}).get("vylkorCase") != ref:
            raise ToolError(f"Callback {eid} needs reconciliation.")
        return {"eventId": eid, "slot": start.isoformat(), "htmlLink": read.get("htmlLink"), "proofAccess": "owner"}
    raise ToolError("Unknown escalation channel.")
