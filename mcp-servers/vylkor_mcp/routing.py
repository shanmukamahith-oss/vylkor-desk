"""Dispatch supervisor notifications to operator-configured destinations."""
from datetime import datetime, timedelta
from email.message import EmailMessage
import os
from urllib.parse import quote

from .common import IST, ToolError, configured, fingerprint
from .http import path_id, required_id, resource_id
from .live import CALENDAR, LiveTools
from .mail import customer_details, format_receipt, maps_link, message_headers, send_customer_escalation, send_message
from .schema import JSON
from .zendesk import Zendesk, ZendeskAccessUnavailable


async def dispatch(provider: LiveTools, channel: str, case: JSON, context: JSON) -> JSON:
    ref, reason = case["reference"], case["reason"]
    if channel == "zendesk":
        zendesk = Zendesk(provider.gateway.client)
        return await zendesk.close_call(case, context) if reason == "SERVICE_COMPLETE" else await zendesk.escalate(case, context)
    if channel == "customer_email":
        return await send_customer_escalation(provider.gateway, provider.session, case, context)
    if channel == "ledger":
        if reason == "SERVICE_COMPLETE":
            return await provider.write_row(required_id("GOOGLE_SHEET_ID"), os.getenv("GOOGLE_SHEET_RANGE", "Service!A:F"),
                                            [ref, case["outcome"], "", "COMPLETED"])
        title = os.getenv("GOOGLE_ESCALATION_SHEET_NAME", "Escalations")
        return await provider.write_row(required_id("GOOGLE_SHEET_ID"), f"'{title}'!A:D",
                                        [ref, case["route"], "HIGH PRIORITY / URGENT", case["createdAt"]], highlight=True)
    if channel == "gmail":
        addr = os.getenv("GOOGLE_SUPERVISOR_EMAIL_" + reason) or configured("GOOGLE_SUPERVISOR_EMAIL")
        if reason == "TECHNICAL_SPECIALIST":
            addr = os.getenv("GOOGLE_DISPATCH_TO") or addr
        profile = context.get("customerProfile") or {}
        verified = bool(context.get("customerUid") and profile.get("uid") == context["customerUid"])
        link = configured("PUBLIC_BASE_URL").rstrip("/") + "/?escalation=" + quote(ref)
        message = EmailMessage()
        message_headers(message, addr, f"[URGENT HIGH PRIORITY] {case['route']} · {ref}",
                        fingerprint(provider.session, "priority-staff-alert", {"reason": reason}))
        message["Importance"] = "high"
        message["X-Priority"] = "1"
        rows = [("Priority", "HIGH PRIORITY / URGENT"), ("Escalation reference", ref), ("Assigned team", case["route"])]
        if number := case.get("zendeskTicketId"):
            rows.append(("Zendesk ticket", "#ZD-" + str(number)))
        links = []
        if verified:
            rows.extend(customer_details(profile))
            if profile.get("phone"):
                links.append(("Call customer", "tel:" + profile["phone"]))
            if profile.get("location") or profile.get("address"):
                links.append(("Directions to customer", maps_link(profile)))
        elif ani := context.get("_phoneCallback"):
            rows.append(("Incoming number (unpaired caller)", ani))
            links.append(("Return call to incoming number", "tel:" + ani))
        turns = [f"{t['speaker']}: {t['text']}" for t in context.get("transcript", [])
                 if t["speaker"] in {"agent", "caller"}]
        rows += [("Customer issue", case.get("summary") or case["route"]),
                 ("Conversation", "\n".join(turns)), ("Received", case.get("createdAt", ""))]
        label = ("Open technician case" if reason == "TECHNICAL_SPECIALIST" else "Open supervisor case")
        primary = (label, link)
        text = format_receipt(message, "Please contact the customer directly as soon as possible by phone or email.",
                              rows, links + [primary], None, primary)
        message.add_attachment(text, subtype="plain", charset="utf-8", filename=ref+"-priority-case.txt")
        return {**await send_message(provider.gateway, message), "priority": "urgent"}
    if channel == "calendar":
        calendar = os.getenv("GOOGLE_ESCALATION_CALENDAR_ID") or configured("GOOGLE_CALENDAR_ID")
        eid = "ec" + (fingerprint(provider.session, "specialist-callback") if case.get("independent") else fingerprint(provider.session, "callback"))[:28]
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
