"""Authenticated provider adapters. Destinations come from operator configuration."""
import base64
from datetime import datetime, timedelta
from email.headerregistry import Address
from email.message import EmailMessage
import json
import os
import re
from urllib.parse import urlparse

import httpx

from .common import IST, ToolError, configured, fingerprint, slides_from_metrics, slot_time
from .http import Gateway, path_id, required_id, resource_id
from .schema import JSON
from .search import DOCS, search, textual_content

SLIDES = "https://slides.googleapis.com/v1/presentations"
CALENDAR = "https://www.googleapis.com/calendar/v3"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"


class LiveTools:
    def __init__(self, client: httpx.AsyncClient, session: str):
        self.gateway = Gateway(client)
        self.session = session
        self.external_id = "vylkor-" + fingerprint(session, "ticket")[:24]

    async def execute(self, name: str, args: JSON) -> JSON:
        if name in ("check_appliance_sensors", "soft_reset_appliance"):
            return await self.home(args["appliance"], reset=name == "soft_reset_appliance")
        if name in ("get_warranty", "search_sop"):
            return await search(self.gateway, args["appliance"], "warranty" if name == "get_warranty" else "sop",
                                args.get("query", ""))
        routes = {"create_ticket": self.create_ticket, "update_ticket": self.update_ticket,
                  "book_dispatch": self.book_dispatch, "append_ledger": self.append_ledger,
                  "send_receipt": self.send_receipt, "generate_slides": self.generate_slides,
                  "create_service_document": self.create_service_document}
        return await routes[name](args)

    async def home(self, appliance: str, *, reset: bool) -> JSON:
        base = configured("HOME_BRIDGE_URL").rstrip("/")
        address = urlparse(base)
        if address.scheme != "https" or not address.hostname or address.username or address.query or address.fragment:
            raise ToolError("Use an operator-configured HTTPS Home bridge.")
        try:
            device = json.loads(configured("HOME_DEVICE_MAP"))[appliance]
            if not isinstance(device, str) or not device.strip():
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError("HOME_DEVICE_MAP requires an enrolled device ID for this appliance.") from exc
        url = f"{base}/devices/{path_id(device)}"
        headers = {"Authorization": "Bearer " + configured("HOME_BRIDGE_TOKEN")}
        async def sensors() -> JSON:
            data = await self.gateway.request("GET", f"{url}/sensors", headers=headers)
            if data.get("deviceId") != device or not isinstance(data.get("sensors"), dict) or not data["sensors"]:
                raise ToolError("The Home bridge returned no matching device telemetry.")
            return data
        before = await sensors()
        if not reset:
            return {"deviceId": device, "appliance": appliance, "sensors": before["sensors"],
                    "observedAt": before.get("observedAt"), "sourceMode": "enrolled-home-bridge"}
        if before.get("resetAllowed") is not True or before.get("hazard") is not False:
            raise ToolError("The device has not confirmed that a remote reset is safe and supported.")
        key = fingerprint(self.session, "reset", {"device": device})
        operation = await self.gateway.request("POST", f"{url}/soft-reset", headers={**headers, "Idempotency-Key": key},
                                              body={"sessionRef": self.external_id})
        op_id = resource_id(operation, "operationId")
        after = await sensors()
        if after.get("lastResetOperationId") != op_id or after.get("resetState") != "completed":
            raise ToolError(f"Reset {op_id} submitted; device completion needs reconciliation.")
        return {"deviceId": device, "appliance": appliance, "operationId": op_id, "resetVerified": True,
                "sensors": after["sensors"], "sourceMode": "enrolled-home-bridge"}

    def zendesk(self) -> tuple[str, dict[str, str]]:
        domain = configured("ZENDESK_SUBDOMAIN")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", domain):
            raise ToolError("ZENDESK_SUBDOMAIN must be a valid account subdomain.")
        if token := os.getenv("ZENDESK_OAUTH_TOKEN"):
            auth = "Bearer " + token
        else:
            userpass = configured("ZENDESK_EMAIL") + "/token:" + configured("ZENDESK_API_TOKEN")
            auth = "Basic " + base64.b64encode(userpass.encode()).decode()
        return f"https://{domain}.zendesk.com/api/v2/tickets", {"Authorization": auth}

    async def create_ticket(self, args: JSON) -> JSON:
        base, headers = self.zendesk()
        existing = await self.gateway.request("GET", f"{base}.json", headers=headers,
                                              params={"external_id": self.external_id})
        tickets = [t for t in existing.get("tickets", []) if t.get("external_id") == self.external_id]
        if len(tickets) > 1:
            raise ToolError("Multiple tickets have this session reference. Reconcile in Zendesk.")
        subject = f"{args['appliance']} service request"
        if tickets:
            ticket = tickets[0]
            if ticket.get("description", "").strip() != args["issue"].strip() or ticket.get("subject") != subject:
                raise ToolError("This session already has a different support ticket.")
        else:
            new = await self.gateway.request("POST", f"{base}.json", headers=headers,
                body={"ticket": {"subject": subject, "comment": {"body": args["issue"], "public": False},
                                 "external_id": self.external_id, "tags": ["vylkor_desk"]}})
            identity = resource_id(new.get("ticket", {}), "id")
            data = await self.gateway.request("GET", f"{base}/{path_id(identity)}.json", headers=headers)
            ticket = data.get("ticket", {})
        if ticket.get("external_id") != self.external_id or ticket.get("subject") != subject:
            raise ToolError("Zendesk ticket readback did not match this session; reconcile the write.")
        return {"ticketId": "ZD-" + resource_id(ticket, "id"), "subject": ticket["subject"], "state": ticket.get("status"),
                "externalId": self.external_id}

    async def update_ticket(self, args: JSON) -> JSON:
        base, headers = self.zendesk()
        identity = args["ticketId"].removeprefix("ZD-")
        if not identity.isdecimal() or not identity.isascii():
            raise ToolError("Use the numeric ticket ID returned by Zendesk.")
        url = f"{base}/{identity}"
        current = await self.gateway.request("GET", f"{url}.json", headers=headers)
        if current.get("ticket", {}).get("external_id") != self.external_id:
            raise ToolError("The ticket does not belong to this session.")
        await self.gateway.request("PUT", f"{url}.json", headers=headers,
                                   body={"ticket": {"comment": {"body": args["note"], "public": False}}})
        comments = await self.gateway.request("GET", f"{url}/comments.json", headers=headers,
                                              params={"sort_order": "desc"})
        note = next((c for c in comments.get("comments", []) if c.get("public") is False
                     and c.get("body", "").strip() == args["note"].strip()), None)
        if not note:
            raise ToolError("Zendesk note submitted; matching private comment readback is pending.")
        return {"ticketId": args["ticketId"], "noteId": resource_id(note, "id"), "note": args["note"], "private": True}

    async def book_dispatch(self, args: JSON) -> JSON:
        target = configured("GOOGLE_CALENDAR_ID")
        start = slot_time(args.get("slot"))
        if start <= datetime.now(IST):
            raise ToolError("Choose a technician visit in the future.")
        end = start + timedelta(hours=1)
        free = await self.gateway.workspace("POST", f"{CALENDAR}/freeBusy", body={
            "timeMin": start.isoformat(), "timeMax": end.isoformat(), "items": [{"id": target}]})
        available = free.get("calendars", {}).get(target)
        if not isinstance(available, dict) or available.get("errors") or available.get("busy") != []:
            raise ToolError("The selected calendar did not confirm availability for this slot.")
        event_id = "vd" + fingerprint(target, "dispatch", {"slot": start.isoformat()})[:30]
        payload: JSON = {"id": event_id, "summary": f"Technician visit · {args['ticketId']}",
            "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Kolkata"},
            "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Kolkata"},
            "extendedProperties": {"private": {"vylkorSession": self.external_id}}}
        technician = os.getenv("GOOGLE_DISPATCH_TO")
        if technician:
            payload["attendees"] = [{"email": technician}]
        events = f"{CALENDAR}/calendars/{path_id(target)}/events"
        await self.gateway.workspace("POST", events, body=payload, params={"sendUpdates": "all" if technician else "none"})
        read = await self.gateway.workspace("GET", f"{events}/{event_id}")
        if (read.get("id") != event_id or read.get("status") != "confirmed" or
                read.get("extendedProperties", {}).get("private", {}).get("vylkorSession") != self.external_id or
                slot_time(read.get("start", {}).get("dateTime", "")) != start):
            raise ToolError(f"Calendar event {event_id} was submitted but its readback did not match.")
        return {"eventId": event_id, "slot": start.isoformat(), "end": end.isoformat(), "timeZone": "Asia/Kolkata",
                "ticketId": args["ticketId"], "htmlLink": read.get("htmlLink"), "calendar": target}

    async def append_ledger(self, args: JSON) -> JSON:
        sheet = required_id("GOOGLE_SHEET_ID")
        target = os.getenv("GOOGLE_SHEET_RANGE", "Service!A:F")
        row = [args["customer"], args["appliance"], args["ticketId"], args["slot"], args.get("cost", 0), self.external_id]
        url = f"{SHEETS}/{sheet}/values"
        result = await self.gateway.workspace("POST", f"{url}/{path_id(target)}:append", body={"values": [row]},
            params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"})
        updates = result.get("updates", {})
        written = resource_id(updates, "updatedRange")
        observed = await self.gateway.workspace("GET", f"{url}/{path_id(written)}", params={"valueRenderOption": "UNFORMATTED_VALUE"})
        if updates.get("updatedRows") != 1 or observed.get("values") != [row]:
            raise ToolError(f"Ledger append submitted. Check the returned range {written} before retrying.")
        return {"spreadsheetId": sheet, "updatedRange": written, "row": row}

    async def send_receipt(self, args: JSON) -> JSON:
        approved = configured("GOOGLE_RECEIPT_TO")
        if args.get("email", approved).casefold() != approved.casefold():
            raise ToolError("Recipient must match the configured prototype receipt address.")
        try:
            destination = Address(addr_spec=approved)
            if not destination.domain or not destination.username:
                raise ValueError
        except (ValueError, IndexError) as exc:
            raise ToolError("GOOGLE_RECEIPT_TO must be a single email address.") from exc
        msg = EmailMessage()
        msg["To"] = destination
        msg["Subject"] = f"Your Vylkor Desk booking · {args['ticketId']}"
        msg["Message-ID"] = f"<{fingerprint(self.session, 'receipt', args)}@vylkor.invalid>"
        msg.set_content(f"Your technician visit for ticket {args['ticketId']} is booked for "
                        f"{slot_time(args['slot']).strftime('%d %b %Y, %I:%M %p')} India time.")
        response = await self.gateway.workspace("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
            body={"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")})
        return {"messageId": resource_id(response, "id"), "recipient": approved, "ticketId": args["ticketId"],
                "slot": args["slot"], "delivery": "accepted-by-gmail"}

    async def create_service_document(self, args: JSON) -> JSON:
        title = "Service summary · " + args["ticketId"]
        created = await self.gateway.workspace("POST", DOCS, body={"title": title})
        doc_id = resource_id(created, "documentId")
        url = f"{DOCS}/{path_id(doc_id)}"
        try:
            await self.gateway.workspace("POST", f"{url}:batchUpdate",
                body={"requests": [{"insertText": {"location": {"index": 1}, "text": args["summary"]}}]})
            doc = await self.gateway.workspace("GET", url)
            if args["summary"] not in "".join(textual_content(doc.get("body", {}))):
                raise ToolError("Text readback did not match.")
        except ToolError as exc:
            raise ToolError(f"Document {doc_id} exists. Reconcile its content before retrying. {exc}") from exc
        return {"documentId": doc_id, "title": title, "url": f"https://docs.google.com/document/d/{path_id(doc_id)}/edit"}

    async def generate_slides(self, args: JSON) -> JSON:
        deck = slides_from_metrics(args["metrics"])
        created = await self.gateway.workspace("POST", SLIDES, body={"title": deck["title"]})
        identity = resource_id(created, "presentationId")
        requests: list[JSON] = []
        for index, page in enumerate(deck["slides"]):
            title_id, body_id = f"vd_title_{index}", f"vd_body_{index}"
            requests.append({"createSlide": {"objectId": f"vd_page_{index}",
                "slideLayoutReference": {"predefinedLayout": "TITLE_AND_BODY"}, "placeholderIdMappings": [
                    {"layoutPlaceholder": {"type": "TITLE", "index": 0}, "objectId": title_id},
                    {"layoutPlaceholder": {"type": "BODY", "index": 0}, "objectId": body_id}]}})
            requests.extend([{"insertText": {"objectId": title_id, "text": page["title"]}},
                             {"insertText": {"objectId": body_id, "text": "\n".join(page["bullets"])}}])
        url = f"{SLIDES}/{path_id(identity)}"
        try:
            await self.gateway.workspace("POST", f"{url}:batchUpdate", body={"requests": requests})
            presentation = await self.gateway.workspace("GET", url)
            pages = {p["objectId"]: p for p in presentation.get("slides", [])}
            for index, slide in enumerate(deck["slides"]):
                read = "".join(textual_content(pages.get(f"vd_page_{index}", {})))
                if not all(text in read for text in [slide["title"], *slide["bullets"]]):
                    raise ToolError("Slide content readback did not match.")
        except ToolError as exc:
            raise ToolError(f"Presentation {identity} exists. Reconcile its content before retrying. {exc}") from exc
        return {**deck, "presentationId": identity, "url": f"https://docs.google.com/presentation/d/{path_id(identity)}/edit"}
