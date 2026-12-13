"""Customer-confirmed, identity-bound booking communications."""
import asyncio
import base64
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from html import escape
from urllib.parse import quote, urlencode

from .common import ToolError, configured, fingerprint, public_ref, slot_time
from .first_contact import receipt_html_proof
from .http import Gateway, required_id, resource_id
from .phone_numbers import public_phones
from .schema import JSON

PHONE_THREAD_TIMEOUT = 1.5
OPERATIONS_CC = "shanmukamahith@gmail.com"


def mailbox(value: str) -> Address:
    try:
        address = Address(addr_spec=value)
        if not address.username or not address.domain:
            raise ValueError
        return address
    except (ValueError, IndexError) as exc:
        raise ToolError("A valid single recipient address is required.") from exc


def service_address(profile: JSON) -> str:
    parts = profile.get("address") or {}
    fields = ("line1", "street", "landmark", "city", "state", "pincode")
    return ", ".join(str(parts[key]).strip() for key in fields if parts.get(key))


def maps_link(profile: JSON) -> str:
    coords = profile.get("location") or {}
    query = f"{coords['lat']},{coords['lng']}" if "lat" in coords and "lng" in coords else service_address(profile)
    return "https://www.google.com/maps/search/?" + urlencode({"api": "1", "query": query})


def calendar_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def calendar_file(ref: str, start: datetime, end: datetime, title: str, location: str, description: str,
                  *, sequence: int | None = None) -> bytes:
    def stamp(value: datetime) -> str:
        return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Vylkor Desk//Service Visit//EN", "CALSCALE:GREGORIAN",
             "BEGIN:VEVENT", f"UID:{ref}@vylkor-desk", "DTSTAMP:" + stamp(datetime.now(UTC)),
             *([f"SEQUENCE:{sequence}"] if sequence is not None else []),
             "DTSTART:" + stamp(start), "DTEND:" + stamp(end), "SUMMARY:" + calendar_text(title),
             "DESCRIPTION:" + calendar_text(description), "LOCATION:" + calendar_text(location), "END:VEVENT", "END:VCALENDAR"]
    folded = []
    for line in lines:
        buffer = b""
        for character in line:
            chunk = character.encode("utf-8")
            if len(buffer) + len(chunk) > 75:
                folded.append(buffer)
                buffer = b" "
            buffer += chunk
        folded.append(buffer)
    return b"\r\n".join(folded) + b"\r\n"


@dataclass(frozen=True, repr=False)
class ZendeskThread:
    tenant: str
    number: str
    encoded_id: str


def customer_profile(context: JSON) -> JSON:
    profile: JSON = context.get("customerProfile") or {}
    if not context.get("customerUid") or profile.get("uid") != context["customerUid"] or not profile.get("email"):
        raise ToolError("Verify your customer profile before sending a service confirmation.")
    return profile


def action_proofs(context: JSON) -> dict[str, JSON]:
    return {a["tool"]: a["payload"]["result"] for a in context.get("actions", []) if a.get("success")}


def customer_details(profile: JSON) -> list[tuple[str, str]]:
    return [("Customer", profile["name"]), ("Email", profile["email"]),
            ("Mobile", profile.get("phone") or "Not provided"),
            ("Service address", service_address(profile) or "Not provided")]


def workspace_links(document: str, ledger: str) -> list[tuple[str, str]]:
    links = [("Service summary", document)] if document else []
    if ledger:
        links.append(("Service ledger", ledger))
    for label, key, template in (
        ("Service ledger", "GOOGLE_SHEET_ID", "https://docs.google.com/spreadsheets/d/{}/edit"),
        ("Service proof folder", "GOOGLE_PROOF_FOLDER_ID", "https://drive.google.com/drive/folders/{}"),
        ("Weekly operations", "GOOGLE_SLIDES_ID", "https://docs.google.com/presentation/d/{}/edit"),
    ):
        if os.getenv(key) and (label != "Service ledger" or not ledger):
            try:
                links.append((label, template.format(required_id(key))))
            except ToolError:
                continue
    return links


def message_headers(message: EmailMessage, recipient: str, subject: str, message_id: str,
                    thread: ZendeskThread | None = None, *, customer: bool = False) -> None:
    message["From"] = Address("Vylkor Desk", addr_spec=OPERATIONS_CC)
    message["To"] = mailbox(recipient)
    copies = [OPERATIONS_CC]
    if thread:
        copies.append(f"support@{thread.tenant}.zendesk.com")
        subject += f" [#ZD-{thread.number}] (Request #{thread.number})"
        message["X-Vylkor-Zendesk-Ticket"] = f"ZD-{thread.number}"
        # Zendesk suspends inbound mail whose Reply-To is one of its own support addresses.
        # The bracketed provider marker in both bodies associates the support CC with this ticket.
        message["Reply-To"] = mailbox(OPERATIONS_CC)
    elif customer and re.fullmatch(r"[a-z0-9][a-z0-9-]*", tenant := (os.getenv("ZENDESK_SUBDOMAIN") or "hcltechnologies-17985")):
        copies.append(f"support@{tenant}.zendesk.com")
    seen = set() if len(copies) > 1 else {recipient.casefold()}
    cc = []
    for address in copies:
        if address.casefold() not in seen:
            cc.append(mailbox(address))
            seen.add(address.casefold())
    if cc:
        message["Cc"] = cc
    message["Subject"] = subject
    message["Message-ID"] = f"<{message_id}@vylkor-desk.invalid>"


def format_receipt(message: EmailMessage, intro: str, rows: list[tuple[str, str]], links: list[tuple[str, str]],
                   thread: ZendeskThread | None, primary: tuple[str, str] | None = None) -> str:
    numbers = public_phones()
    existing = {url for _, url in links}
    links = [*links, *((label, "tel:" + number) for label, key in (("US hotline", "hotline"), ("India hotline", "indiaHotline"))
                      if (number := numbers[key]) and "tel:" + number not in existing)]
    if thread:
        ticket_address = f"support+id{thread.encoded_id}@{thread.tenant}.zendesk.com"
        links = [*links, ("Email this ticket", "mailto:" + ticket_address)]
    text = "\n\n".join([intro, "\n".join(f"{k}: {v}" for k, v in rows),
                        "\n".join(f"{label}: {url}" for label, url in links)])
    marker = f"[{thread.encoded_id}]" if thread else ""
    message.set_content(text + ("\n\nZendesk thread " + marker if marker else ""))
    table = "".join(f'<tr><th align="left" style="padding:7px 12px 7px 0">{escape(k)}</th><td>{escape(str(v))}</td></tr>'
                    for k, v in rows)
    link_html = "".join(f'<p><a style="color:#075e60" href="{escape(url, quote=True)}">{escape(label)}</a></p>'
                        for label, url in links)
    button = (f'<p><a style="background:#075e60;color:white;padding:12px 16px;border-radius:5px;'
              f'display:inline-block" href="{escape(primary[1], quote=True)}">{escape(primary[0])}</a></p>') if primary else ""
    footer = f"<small>Zendesk thread {escape(marker)}</small>" if marker else ""
    message.add_alternative('<html><body style="font:16px/1.5 Arial,sans-serif;color:#182a30;max-width:640px;margin:auto;padding:20px">'
                            f'<h1 style="color:#075e60">Vylkor Desk</h1><p>{escape(intro)}</p><table>{table}</table>'
                            f'{button}{link_html}{footer}</body></html>', subtype="html")
    return text


def conversation_details(context: JSON) -> list[tuple[str, str]]:
    menu = context.get("serviceMenu") or {}
    rows = [("Service menu", f"{menu['option']} · {menu['label']}" if menu else "Natural conversation")]
    notes = []
    for action in context.get("actions", []):
        args = (action.get("payload") or {}).get("arguments") or {}
        if action.get("tool") == "record_first_contact_fix" and context.get("_fixed"):
            notes.append(str(args.get("resolution") or "Customer confirmed the issue was resolved."))
        if action.get("success") and action["tool"] in {"check_appliance_sensors", "diagnose_or_reset_appliance"}:
            notes.append("The service desk completed " + str(args.get("operation") or "a sensor check") +
                         " for " + str(args.get("appliance") or "the appliance") + ".")
    if context.get("_fixed") and not notes:
        notes.append("Customer confirmed a first-contact fix.")
    if notes:
        rows.append(("Troubleshooting", " ".join(notes)[:1800]))
    return rows


def booking_message(session: str, args: JSON, context: JSON, *, specialist: bool,
                    thread: ZendeskThread | None = None, native: bool = False) -> EmailMessage:
    profile = customer_profile(context)
    if not all(profile.get(k) for k in ("name", "email", "phone", "address")):
        raise ToolError("The signed-in customer must complete their contact and service profile.")
    proofs = action_proofs(context)
    booking, doc = proofs.get("book_dispatch", {}), proofs.get("create_service_document", {})
    ticket, ref = args["ticketId"], public_ref(session)
    if booking.get("ticketId") != ticket or booking.get("slot") != args["slot"] or not booking.get("htmlLink"):
        raise ToolError("A matching confirmed Calendar event is required before sending.")
    policy = (doc.get("policySource") or {}).get("url")
    info: JSON = next((a["payload"]["arguments"] for a in context["actions"] if a["tool"] == "create_ticket"), {})
    appliance, issue = info.get("appliance", "Appliance"), info.get("issue", "A specialist inspection was requested.")
    start = slot_time(args["slot"])
    end = start + timedelta(hours=1)
    date_label = start.strftime("%A, %d %B %Y at %I:%M %p IST")
    address = service_address(profile)
    title = f"Vylkor Desk technical specialist · {ticket}"
    description = f"{appliance} service visit. Ticket {ticket}. Service reference {ref}."
    calendar = "https://calendar.google.com/calendar/render?" + urlencode({
        "action": "TEMPLATE", "text": title, "dates": start.strftime("%Y%m%dT%H%M%S")+"/"+end.strftime("%Y%m%dT%H%M%S"),
        "ctz": "Asia/Kolkata", "details": description, "location": address})
    rows = customer_details(profile) + conversation_details(context) + [("Appliance", appliance), ("Reported issue and triage", issue),
            ("Visit type", "On-site technical specialist"), ("Firestore ticket", ticket),
            ("Service reference", ref), ("Scheduled visit", date_label)]
    links = [("Navigate to the service address", maps_link(profile)), ("Google Calendar event", booking["htmlLink"]),
             ("Appointment verification", configured("PUBLIC_BASE_URL").rstrip("/")+"/visits/"+ref)]
    links.extend(workspace_links(doc.get("url", ""), proofs.get("append_ledger", {}).get("url", "")))
    zd = proofs.get("sync_zendesk_booking")
    if zd and zd.get("zendeskTicketId") and (thread or specialist):
        number = str(zd["zendeskTicketId"])
        if thread and (thread.number != number or thread.tenant != zd["zendeskTenant"]):
            raise ToolError("The email thread and the verified booking ticket differ.")
        rows.append(("Zendesk ticket", "#ZD-" + number))
        links.append(("Open Zendesk ticket #ZD-" + number, zd["url"] if specialist else zd["customerUrl"]))
    elif native or (zd or {}).get("ticketingMode") == "FIRESTORE NATIVE":
        rows.append(("Ticketing", "FIRESTORE NATIVE"))
    elif any(a["tool"] == "sync_zendesk_booking" for a in context.get("actions", [])):
        rows.append(("Zendesk ticket", "Pending verification"))
    mirror = proofs.get("publish_visit_reference") or {}
    if mirror.get("url"):
        links.append(("Public Calendar event", mirror["url"]))
    else:
        rows.append(("Public Calendar link", "Pending verification. Your specialist appointment is confirmed."))
    links.append(("Add to Google Calendar", calendar))
    if specialist and policy:
        links.append(("Service procedure", policy))
    msg = EmailMessage()
    recipient = (os.getenv("GOOGLE_DISPATCH_TO") or OPERATIONS_CC) if specialist else profile["email"]
    subject = f"[VYLKOR DISPATCH] {appliance} specialist visit" if specialist else "Your Vylkor Desk service visit is confirmed"
    # Staff dispatch is a separate private notification. Never thread its internal links into a customer ticket.
    message_headers(msg, recipient, subject + f" · {ticket}", fingerprint(session, "dispatch-mail" if specialist else "customer-mail"), thread, customer=not specialist)
    intro = ("A technical specialist visit is ready for dispatch." if specialist else
             f"Hello {profile['name']}, I’m sorry your {appliance} has been giving you trouble. "
             "Your technical specialist visit is confirmed. Here are the details we recorded.")
    primary = ("Call customer", "tel:" + profile["phone"]) if specialist else ("Add to Google Calendar", calendar)
    text = format_receipt(msg, intro, rows, links, thread, primary)
    msg.add_attachment(calendar_file(ref, start, end, title, address, description), maintype="text", subtype="calendar", filename=ref+".ics")
    msg.add_attachment(text, subtype="plain", charset="utf-8", filename=ticket+"-service-summary.txt")
    return msg


async def send_message(gateway: Gateway, message: EmailMessage) -> JSON:
    result = await gateway.workspace("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                                     body={"raw": base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")})
    mid = resource_id(result, "id")
    return {"messageId": mid, "delivery": "accepted-by-gmail", "proofAccess": "owner",
            "url": "https://mail.google.com/mail/u/0/#all/"+quote(str(result.get("threadId") or mid), safe="")}


async def send_booking_mail(gateway: Gateway, session: str, args: JSON, context: JSON, *, specialist: bool) -> JSON:
    from .zendesk import Zendesk, enabled
    profile = customer_profile(context)
    thread = None
    native = False
    if not specialist and enabled():
        receipt = action_proofs(context).get("sync_zendesk_booking") or {}
        native = receipt.get("ticketingMode") == "FIRESTORE NATIVE"
        if receipt.get("zendeskTicketId") and not native:
            try:
                lookup = Zendesk(gateway.client).mail_thread(receipt, profile["email"], args["ticketId"])
                if context.get("sourceChannel") == "google-cx":
                    async with asyncio.timeout(PHONE_THREAD_TIMEOUT):
                        thread = await lookup
                else:
                    thread = await lookup
            except (ToolError, OSError, TimeoutError):
                native = True
    msg = booking_message(session, args, context, specialist=specialist, thread=thread, native=native)
    return {**await send_message(gateway, msg), "ticketId": args["ticketId"], "slot": args["slot"]}


async def send_complaint_mail(gateway: Gateway, session: str, context: JSON, ticket_id: str, zd: JSON, args: JSON) -> JSON:
    from .zendesk import Zendesk, ZendeskAccessUnavailable, enabled
    profile = customer_profile(context)
    thread = None
    if enabled() and zd.get("ticketingMode") != "FIRESTORE NATIVE":
        try:
            thread = await Zendesk(gateway.client).mail_thread(zd, profile["email"], ticket_id)
        except ZendeskAccessUnavailable:
            pass
    proofs = action_proofs(context)
    rows = customer_details(profile) + conversation_details(context) + [("Firestore ticket", ticket_id), ("Appliance", args["appliance"]),
            ("Reported issue", args["issue"]), ("Specialist visit", "No appointment scheduled")]
    document = args.get("documentUrl") or proofs.get("create_service_document", {}).get("url", "")
    ledger = args.get("ledgerUrl") or proofs.get("append_ledger", {}).get("url", "")
    links = [("Service address on Google Maps", maps_link(profile)), *workspace_links(document, ledger)]
    if thread:
        rows.append(("Zendesk ticket", "#ZD-" + thread.number))
        links.append(("Open Zendesk ticket #ZD-" + thread.number, zd["customerUrl"]))
    msg = EmailMessage()
    message_headers(msg, profile["email"], "We received your service complaint · " + ticket_id,
                    fingerprint(session, "complaint-mail"), thread, customer=True)
    intro = (f"Hello {profile['name']}, I’m sorry you’re having trouble with your {args['appliance']}. "
             "We’ve recorded your complaint. You can follow its progress using the ticket reference below.")
    text = format_receipt(msg, intro, rows, links, thread)
    msg.add_attachment(text, subtype="plain", charset="utf-8", filename=ticket_id+"-service-summary.txt")
    return {**await send_message(gateway, msg), "ticketId": ticket_id}


async def send_customer_escalation(gateway: Gateway, session: str, case: JSON, context: JSON) -> JSON:
    from .zendesk import Zendesk, ZendeskAccessUnavailable
    profile = customer_profile(context)
    proof: JSON = next((d.get("data", {}) for d in case["dispatches"] if d["name"] == "zendesk"
                  and d.get("reason") == case["reason"] and (d.get("data", {}).get("zendeskTicketId") or d.get("data", {}).get("ticketingMode") == "FIRESTORE NATIVE")), {})
    native = proof.get("ticketingMode") == "FIRESTORE NATIVE"
    if not proof.get("routingVerified") and not native:
        raise ToolError("The customer handoff email awaits verified Zendesk ticket and queue details.")
    thread = None
    if not native:
        try:
            thread = await Zendesk(gateway.client).mail_thread(proof, profile["email"], proof["zendeskExternalId"])
        except ZendeskAccessUnavailable:
            native = True
    outputs = {d["name"]: d.get("data") or {} for d in case["dispatches"] if d.get("success") and d.get("reason") == case["reason"]}
    closing = case["reason"] == "SERVICE_COMPLETE"
    rows = customer_details(profile) + conversation_details(context) + [
        ("Service reference" if closing else "Handoff reference", case["reference"]),
        (("Service team" if closing else "Requested team"), case["route"])]
    rows.append(("Zendesk ticket", "#ZD-" + thread.number) if thread else ("Ticketing", "FIRESTORE NATIVE"))
    tid = outputs.get("ticket", {}).get("ticketId") or (proof["zendeskExternalId"] if proof.get("zendeskExternalId", "").startswith("VKT-") else "")
    if tid:
        rows.append(("Firestore ticket", tid))
    if not closing:
        rows.extend([("Priority", "HIGH PRIORITY / URGENT"), ("Issue summary", case.get("summary") or case["route"])])
    rows.append(("Outcome", case.get("outcome") or "Assigned for urgent direct follow-up."))
    links = [("Open Zendesk ticket #ZD-" + thread.number, proof["customerUrl"])] if thread else []
    if profile.get("location") or profile.get("address"):
        links.append(("Service address on Google Maps", maps_link(profile)))
    links += workspace_links(outputs.get("document", {}).get("url", ""), outputs.get("ledger", {}).get("url", ""))
    booking = action_proofs(context)
    if calendar := booking.get("publish_visit_reference", {}).get("url") or booking.get("book_dispatch", {}).get("htmlLink"):
        links.append(("Calendar event", calendar))
    msg = EmailMessage()
    subject = "Your Vylkor Desk service summary" if closing else "HIGH PRIORITY / URGENT · Your Vylkor Desk case"
    message_headers(msg, profile["email"], subject + " · " + case["reference"],
                    fingerprint(session, "service-final", {"reason": case["reason"]}), thread, customer=True)
    if not closing:
        msg["Importance"] = "high"
        msg["X-Priority"] = "1"
    intro = (f"Hello {profile['name']}, thank you for calling Vylkor Desk. Here is your service summary."
             if closing else f"Hello {profile['name']}, I’m sorry for the trouble. Your case is marked HIGH PRIORITY / URGENT. Our {case['route']} will contact you directly as soon as possible by phone or email.")
    receipt_proof: JSON = {}
    if closing and context.get("_fixed"):
        marker = "VD-RCPT-" + fingerprint(session, "first-contact-customer-receipt", {"reference": case["reference"]})
        rows.append(("Service receipt ID", marker))
        receipt_proof["receiptMarker"] = marker
    text = format_receipt(msg, intro, rows, links, thread)
    if receipt_proof or not closing and thread:
        html = msg.get_body(preferencelist=("html",))
        if html is None:
            raise ToolError("First-contact receipt HTML could not be verified.")
        receipt_proof["receiptHtmlSha256"] = receipt_html_proof(str(html.get_content()))
    msg.add_attachment(text, subtype="plain", charset="utf-8", filename=case["reference"]+"-service-summary.txt")
    if visit := booking.get("book_dispatch"):
        if visit.get("slot"):
            start = slot_time(visit["slot"])
            msg.add_attachment(calendar_file(public_ref(session), start, start + timedelta(hours=1), "Vylkor Desk specialist visit",
                                             service_address(profile), "Confirmed visit · " + visit.get("ticketId", "")),
                               maintype="text", subtype="calendar", filename=public_ref(session)+".ics")
    if context.get("sourceChannel") == "google-cx" and not booking.get("book_dispatch", {}).get("slot"):
        from .phone_calendar import add_case_task
        add_case_task(msg, session, case, closing)
    return {**await send_message(gateway, msg), **receipt_proof, "priority": "normal" if closing else "urgent", **({"zendeskTicketId": thread.number} if thread else {"ticketingMode": "FIRESTORE NATIVE"})}
