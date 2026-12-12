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
                                        [ref, case["route"], "ESCALATED", case["createdAt"]], highlight=True)
    if channel == "gmail":
        addr = os.getenv("GOOGLE_SUPERVISOR_EMAIL_" + reason) or configured("GOOGLE_SUPERVISOR_EMAIL")
        profile = context.get("customerProfile") or {}
        tech = reason == "TECHNICAL_SPECIALIST"
        if tech:
            addr = os.getenv("GOOGLE_DISPATCH_TO") or addr
            verified = context.get("customerUid") and profile.get("uid") == context["customerUid"]
            zd: JSON = next((d["data"] for d in case["dispatches"] if d["name"] == "zendesk" and d.get("success") and d.get("reason") == reason), {})
            thread = None
            if verified and zd.get("zendeskTicketId"):
                try:
                    thread = await Zendesk(provider.gateway.client).mail_thread(zd, profile["email"], zd["zendeskExternalId"])
                except ZendeskAccessUnavailable:
                    pass
            message = EmailMessage()
            message_headers(message, addr, "Specialist handoff requested · " + ref,
                            fingerprint(provider.session, "specialist-alert"), thread)
            message["Importance"] = "high"
            rows = [("Handoff", ref), ("Queue", case["route"])]
            links = []
            if verified:
                rows.extend(customer_details(profile))
                if profile.get("location") or profile.get("address"):
                    links.append(("Directions to customer", maps_link(profile)))
                if profile.get("phone"):
                    links.append(("Call customer", "tel:" + profile["phone"]))
            elif ani := context.get("_phoneCallback"):
                rows.append(("Incoming callback number (unpaired caller)", ani))
                links.append(("Return this call", "tel:" + ani))
            rows.extend((d["name"].title(), str(d["externalId"])) for d in case["dispatches"] if d.get("success"))
            text = format_receipt(message, "The caller requested a technical specialist. Please review their case and arrange contact.",
                                  rows, links, thread)
            message.add_attachment(text, subtype="plain", charset="utf-8", filename=ref+"-handoff.txt")
            return {**await send_message(provider.gateway, message), "priority": "high"}
        link = configured("PUBLIC_BASE_URL").rstrip("/") + "/?escalation=" + quote(ref)
        message = EmailMessage()
        message_headers(message, addr, f"[Urgent] Vylkor warm handoff · {ref}",
                        fingerprint(provider.session, "supervisor-alert", {"reason": reason}))
        message["Importance"] = "high"
        message["X-Priority"] = "1"
        actions = [f"{a['tool']}: {a['status']}" for a in context.get("actions", [])[-10:]]
        turns = [f"{t['speaker']}: {t['text'][:500]}" for t in context.get("transcript", [])[-6:]]
        customer = context.get("customerProfile", {}).get("name")
        contact = ([f"{key}: {value}" for key, value in customer_details(profile)] + ["Directions: " + maps_link(profile)]
                   if context.get("customerUid") and profile.get("uid") == context["customerUid"] else [])
        if not contact and context.get("_phoneCallback"):
            contact.append("Incoming callback number (unpaired caller): " + context["_phoneCallback"])
        message.set_content("\n".join([f"Case: {ref}", f"Severity: {case['severity']}", f"Trigger: {reason}",
            f"Team: {case['route']}", f"Customer: {customer or 'Details not supplied'}",
            *contact, "Recent transcript:", *turns, "Executed actions:", *actions, "Open the private supervisor console:", link]))
        return {**await send_message(provider.gateway, message), "priority": "high"}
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
