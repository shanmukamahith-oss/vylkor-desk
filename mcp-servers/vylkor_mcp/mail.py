"""Customer-confirmed, identity-bound booking communications."""
import base64
from datetime import UTC, datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
from html import escape
from urllib.parse import quote, urlencode

from .common import ToolError, configured, fingerprint, public_ref, slot_time
from .http import Gateway, required_id, resource_id
from .schema import JSON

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


def calendar_file(ref: str, start: datetime, end: datetime, title: str, location: str, description: str) -> bytes:
    def stamp(value: datetime) -> str:
        return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Vylkor Desk//Service Visit//EN", "CALSCALE:GREGORIAN",
             "BEGIN:VEVENT", f"UID:{ref}@vylkor-desk", "DTSTAMP:" + stamp(datetime.now(UTC)),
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


def booking_message(session: str, args: JSON, context: JSON, *, specialist: bool) -> EmailMessage:
    import os
    profile = context.get("customerProfile") or {}
    if not profile.get("uid") or profile["uid"] != context.get("customerUid") or not all(profile.get(k) for k in ("name", "email", "phone", "address")):
        raise ToolError("The signed-in customer must complete their contact and service profile.")
    proofs = {a["tool"]: a["payload"]["result"] for a in context.get("actions", []) if a.get("success")}
    booking = proofs.get("book_dispatch") or {}
    doc = proofs.get("create_service_document") or {}
    ledger = proofs.get("append_ledger") or {}
    ticket = args["ticketId"]
    ref = public_ref(session)
    if booking.get("ticketId") != ticket or booking.get("slot") != args["slot"] or not booking.get("htmlLink") or not doc.get("url"):
        raise ToolError("Verified calendar and service document links are required before sending.")
    policy = (doc.get("policySource") or {}).get("url")
    if specialist and not policy:
        raise ToolError("The specialist dispatch requires a verified service policy link.")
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
        "ctz":"Asia/Kolkata", "details":description, "location":address})
    rows = [("Customer", profile["name"]), ("Mobile", profile["phone"]), ("Service address", address),
            ("Appliance", appliance), ("Reported issue and triage", issue), ("Visit type", "On-site technical specialist"),
            ("Ticket", ticket), ("Service reference", ref), ("Scheduled visit", date_label)]
    links = [("Navigate to the service address", maps_link(profile)), ("Service summary", doc["url"]),
             ("Google Calendar event", booking["htmlLink"]), ("Appointment verification", configured("PUBLIC_BASE_URL").rstrip("/")+"/visits/"+ref)]
    zd = proofs.get("sync_zendesk_booking")
    if zd:
        number = zd["zendeskTicketId"]
        rows.append(("Zendesk ticket", "#ZD-" + str(number)))
        links.append(("Open Zendesk ticket #ZD-" + str(number), zd["url"] if specialist else zd["customerUrl"]))
    elif any(a["tool"] == "sync_zendesk_booking" for a in context.get("actions", [])):
        rows.append(("Zendesk ticket", "Pending verification"))
    mirror = proofs.get("publish_visit_reference") or {}
    if mirror.get("url"):
        links.append(("Public Calendar event", mirror["url"]))
    else:
        rows.append(("Public Calendar link", "Pending verification. Your specialist appointment is confirmed."))
    if specialist:
        links.append(("Service procedure", policy))
    else:
        sheet = ledger.get("url") or f"https://docs.google.com/spreadsheets/d/{required_id('GOOGLE_SHEET_ID')}/edit"
        links.extend([("Add to Google Calendar", calendar), ("Service ledger", sheet),
                      ("Service proof folder", "https://drive.google.com/drive/folders/" + required_id("GOOGLE_PROOF_FOLDER_ID")),
                      ("Weekly operations", f"https://docs.google.com/presentation/d/{required_id('GOOGLE_SLIDES_ID')}/edit")])
    msg = EmailMessage()
    msg["To"] = mailbox(os.getenv("GOOGLE_DISPATCH_TO") or OPERATIONS_CC) if specialist else mailbox(profile["email"])
    msg["Cc"] = mailbox(OPERATIONS_CC)
    msg["Subject"] = (f"[VYLKOR DISPATCH] {appliance} specialist visit" if specialist else "Your Vylkor Desk service visit is confirmed") + f" · {ticket}"
    msg["Message-ID"] = f"<{fingerprint(session, 'dispatch-mail' if specialist else 'customer-mail')}@vylkor-desk>"
    intro = "A technical specialist visit is ready for dispatch." if specialist else f"Hello {profile['name']}, your technical specialist visit is confirmed."
    msg.set_content(intro+"\n\n"+"\n".join(f"{k}: {v}" for k,v in rows)+"\n\n"+"\n".join(f"{label}: {url}" for label,url in links))
    table = "".join(f'<tr><th align="left" style="padding:7px 12px 7px 0">{escape(k)}</th><td>{escape(str(v))}</td></tr>' for k,v in rows)
    link_html = "".join(f'<p><a style="color:#075e60" href="{escape(str(u),quote=True)}">{escape(k)}</a></p>' for k,u in links)
    primary_link = "tel:"+profile["phone"] if specialist else calendar
    primary_label = "Call customer" if specialist else "Add to Google Calendar"
    msg.add_alternative('<html><body style="font:16px/1.5 Arial,sans-serif;color:#182a30;max-width:640px;margin:auto;padding:20px">'
        '<h1 style="color:#075e60">Vylkor Desk</h1><p>'+escape(intro)+'</p><table>'+table+'</table><p><a style="background:#075e60;color:white;'
        'padding:12px 16px;border-radius:5px;display:inline-block" href="'+escape(primary_link,quote=True)+'">'+primary_label+'</a></p>'+link_html+'</body></html>',subtype="html")
    if not specialist:
        msg.add_attachment(calendar_file(ref,start,end,title,address,description), maintype="text",subtype="calendar",filename=ref+".ics")
    return msg


async def send_booking_mail(gateway: Gateway, session: str, args: JSON, context: JSON, *, specialist: bool) -> JSON:
    msg = booking_message(session,args,context,specialist=specialist)
    result = await gateway.workspace("POST","https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                                     body={"raw":base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")})
    mid = resource_id(result,"id")
    return {"messageId":mid, "ticketId":args["ticketId"], "slot":args["slot"], "delivery":"accepted-by-gmail",
            "proofAccess":"owner","url":"https://mail.google.com/mail/u/0/#all/"+quote(str(result.get("threadId") or mid),safe="")}
