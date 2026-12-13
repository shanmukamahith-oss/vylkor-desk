"""Authenticated provider adapters. Destinations come from operator configuration."""
from datetime import datetime, timedelta
import json
import os
import re
from urllib.parse import quote, urlparse

import httpx

from .common import IST, SlotUnavailable, ToolError, configured, fingerprint, public_ref, slides_from_metrics, slot_time
from .mail import mailbox, send_booking_mail
from .http import Gateway, ProviderHTTPError, path_id, required_id, resource_id
from .schema import JSON
from .search import DOCS, DRIVE, booking_policy, search, textual_content

SLIDES = "https://slides.googleapis.com/v1/presentations"
CALENDAR = "https://www.googleapis.com/calendar/v3"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"


def document_requests(text: str, start_index: int, policy: JSON | None) -> list[JSON]:
    requests: list[JSON] = [{"insertText": {"location": {"index": start_index}, "text": text}}]
    if policy:
        url = policy["url"]
        start = start_index + len(text[:text.rindex(url)].encode("utf-16-le")) // 2
        requests.append({"updateTextStyle": {"range": {"startIndex": start, "endIndex": start + len(url)},
                         "textStyle": {"link": {"url": url}}, "fields": "link"}})
    return requests


def policy_citation(policy: JSON) -> str:
    return f"\nService policy: {policy['title']}\n{policy['url']}"


def document_links(body: JSON) -> set[str]:
    return {element.get("textRun", {}).get("textStyle", {}).get("link", {}).get("url", "")
            for block in body.get("content", []) for element in block.get("paragraph", {}).get("elements", [])}


class LiveTools:
    def __init__(self, client: httpx.AsyncClient, session: str, context: JSON | None = None):
        self.context = context or {}
        self.gateway = Gateway(client)
        self.session = session
        self.external_id = "vylkor-" + fingerprint(session, "ticket")[:24]

    async def execute(self, name: str, args: JSON) -> JSON:
        if name in ("check_appliance_sensors", "soft_reset_appliance"):
            return await self.home(args["appliance"], reset=name == "soft_reset_appliance")
        if name in ("get_warranty", "search_sop"):
            return await search(self.gateway, args["appliance"], "warranty" if name == "get_warranty" else "sop",
                                args.get("query", ""))
        if name in {"send_receipt", "send_dispatch"}:
            return await send_booking_mail(self.gateway, self.session, args, self.context, specialist=name == "send_dispatch")
        routes = {"publish_visit_reference":self.publish_visit_reference, "book_dispatch": self.book_dispatch, "append_ledger": self.append_ledger,
                  "generate_slides": self.generate_slides,
                  "create_service_document": self.create_service_document}
        return await routes[name](args)

    async def home(self, appliance: str, *, reset: bool) -> JSON:
        base = configured("HOME_BRIDGE_URL").rstrip("/")
        address = urlparse(base)
        if address.scheme != "https" or not address.hostname or address.username or address.query or address.fragment:
            raise ToolError("Use an operator-configured HTTPS Home bridge.")
        try:
            owner = self.context.get("customerUid")
            if not owner:
                raise ToolError("No signed-in appliance owner.")
            device = json.loads(configured("HOME_DEVICE_MAP"))[owner][appliance]
            if not isinstance(device, str) or not device.strip():
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolError("No enrolled appliance was found for this customer.") from exc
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

    async def dispatch_busy(self, start: datetime, end: datetime) -> list[tuple[float, float]]:
        events = f"{CALENDAR}/calendars/{path_id(configured('GOOGLE_CALENDAR_ID'))}/events"
        params = {"timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents":"true",
                  "showDeleted":"false", "maxResults":"250", "timeZone":"Asia/Kolkata",
                  "fields":"kind,items(status,transparency,start,end),nextPageToken"}
        busy = []
        for _ in range(8):
            page = await self.gateway.workspace("GET", events, params=params)
            items = page.get("items", [] if page.get("kind") == "calendar#events" else None)
            if not isinstance(items, list):
                raise ToolError("Calendar availability could not be verified.")
            for item in items:
                if item.get("status") == "cancelled" or item.get("transparency") == "transparent":
                    continue
                bounds = []
                for key in ("start", "end"):
                    edge = item.get(key) or {}
                    raw = edge.get("dateTime") or (edge.get("date", "") + "T00:00")
                    bounds.append(slot_time(raw).timestamp())
                busy.append((bounds[0], bounds[1]))
            if not page.get("nextPageToken"):
                return busy
            params["pageToken"] = resource_id(page, "nextPageToken")
        raise ToolError("Calendar availability could not be verified across all result pages.")

    async def book_dispatch(self, args: JSON) -> JSON:
        target = configured("GOOGLE_CALENDAR_ID")
        start = slot_time(args.get("slot"))
        if start <= datetime.now(IST):
            raise ToolError("Choose a technician visit in the future.")
        end = start + timedelta(hours=1)
        events = f"{CALENDAR}/calendars/{path_id(target)}/events"
        event_id = "vd" + fingerprint(target, "dispatch", {"session":self.external_id, "slot":start.isoformat()})[:30]
        legacy_id = "vd" + fingerprint(target, "dispatch", {"slot":start.isoformat()})[:30]
        existing = ""
        query = {"timeMin": start.isoformat(), "timeMax": end.isoformat(), "singleEvents": "true",
                 "showDeleted": "false", "maxResults": "250",
                 "fields": "kind,items(id,status,transparency,extendedProperties/private),nextPageToken"}
        for _ in range(8):
            page = await self.gateway.workspace("GET", events, params=query)
            items = page.get("items", [] if page.get("kind") == "calendar#events" else None)
            if not isinstance(items, list):
                raise ToolError("Calendar did not return a verifiable availability response.")
            for item in items:
                if not isinstance(item, dict):
                    raise ToolError("Calendar returned an invalid availability record.")
                if item.get("status") == "cancelled" or item.get("transparency") == "transparent":
                    continue
                if (item.get("id") in {event_id, legacy_id}
                        and item.get("extendedProperties", {}).get("private", {}).get("vylkorSession") == self.external_id):
                    existing = item["id"]
                else:
                    raise SlotUnavailable("The selected calendar did not confirm availability for this slot.")
            if not page.get("nextPageToken"):
                break
            query["pageToken"] = resource_id(page, "nextPageToken")
        else:
            raise ToolError("Calendar availability could not be verified across all result pages.")
        event_id = existing or event_id
        payload: JSON = {"id": event_id, "summary": f"Technician visit · {args['ticketId']}",
            "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Kolkata"},
            "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Kolkata"},
            "extendedProperties": {"private": {"vylkorSession": self.external_id}}}
        email = (self.context.get("customerProfile") or {}).get("email")
        if email:
            payload.update(attendees=[{"email": str(mailbox(email))}], guestsCanInviteOthers=False, guestsCanSeeOtherGuests=False)
        if not existing:
            try:
                await self.gateway.workspace("POST", events, body=payload, params={"sendUpdates": "none"})
            except ToolError:
                # A timeout can follow a successful insert. Reconcile the deterministic
                # event before treating the submission as unverified.
                pass
        read = await self.gateway.workspace("GET", f"{events}/{event_id}")
        if (read.get("id") != event_id or read.get("status") != "confirmed" or
                read.get("extendedProperties", {}).get("private", {}).get("vylkorSession") != self.external_id or
                read.get("start", {}).get("dateTime") is None or read.get("end", {}).get("dateTime") is None or
                slot_time(read["start"]["dateTime"]) != start or slot_time(read["end"]["dateTime"]) != end):
            raise ToolError(f"Calendar event {event_id} was submitted but its readback did not match.")
        return {"eventId": event_id, "slot": start.isoformat(), "end": end.isoformat(), "timeZone": "Asia/Kolkata",
                "ticketId": args["ticketId"], "htmlLink": read.get("htmlLink"), "calendar": target}

    async def publish_visit_reference(self, args: JSON) -> JSON:
        target = configured("GOOGLE_PUBLIC_CALENDAR_ID")
        if target == configured("GOOGLE_CALENDAR_ID"):
            raise ToolError("The public reference calendar must be separate from the operational schedule.")
        verified: JSON = next((a["payload"]["result"] for a in self.context.get("actions", [])
                         if a["tool"] == "book_dispatch" and a.get("success")), {})
        if not verified.get("eventId") or any(verified.get(k) != args[k] for k in ("ticketId","slot")):
            raise ToolError("A confirmed primary appointment is required for this reference.")
        ref = public_ref(self.session)
        title = f"Service visit · {ref}"
        start = slot_time(verified["slot"])
        end = start + timedelta(hours=1)
        eid = "vr"+fingerprint(ref,"public-calendar")[:30]
        collection = f"{CALENDAR}/calendars/{path_id(target)}/events"
        endpoint = f"{collection}/{eid}"
        feed = "https://calendar.google.com/calendar/ical/"+path_id(target)+"/public/basic.ics"
        # The Workspace owner grant authenticates event writes. This probe is deliberately anonymous.
        try:
            async with self.gateway.client.stream("GET",feed,headers={"Range":"bytes=0-4095"}) as source:
                if source.status_code not in (200,206):
                    raise ToolError("The reference calendar is awaiting public reader access.")
                sample = bytearray()
                async for chunk in source.aiter_bytes(chunk_size=2048):
                    sample.extend(chunk)
                    if b"BEGIN:VCALENDAR" in sample or len(sample)>=4096:
                        break
                if b"BEGIN:VCALENDAR" not in sample:
                    raise ToolError("Public calendar feed could not be verified.")
        except httpx.RequestError as exc:
            raise ToolError("Public calendar access could not be verified.") from exc
        try:
            read = await self.gateway.workspace("GET",endpoint)
        except ProviderHTTPError as exc:
            if exc.status_code != 404:
                raise
            payload = {"id":eid,"summary":title,"visibility":"public",
                       "start":{"dateTime":start.isoformat(),"timeZone":"Asia/Kolkata"},
                       "end":{"dateTime":end.isoformat(),"timeZone":"Asia/Kolkata"}}
            try:
                await self.gateway.workspace("POST",collection,body=payload,params={"sendUpdates":"none"})
            except ToolError:
                # A lost response or concurrent insertion can still mean success. Reconcile by the original ID.
                pass
            try:
                read = await self.gateway.workspace("GET",endpoint)
            except ToolError as err:
                raise ToolError(f"Public calendar event {eid} requires readback. The primary appointment is retained.") from err
        url = read.get("htmlLink", "")
        parsed = urlparse(url)
        if (read.get("id") != eid or read.get("status") != "confirmed" or read.get("summary") != title
                or read.get("visibility") != "public" or not read.get("start",{}).get("dateTime") or not read.get("end",{}).get("dateTime")
                or slot_time(read["start"]["dateTime"]) != start or slot_time(read["end"]["dateTime"]) != end
                or parsed.scheme != "https" or parsed.hostname not in {"www.google.com","calendar.google.com"}
                or any(read.get(k) for k in ("attendees","location","description","extendedProperties","attachments","conferenceData"))):
            raise ToolError(f"Public calendar event {eid} has unexpected content. Reconcile before sharing its link.")
        return {"eventId":eid,"reference":ref,"slot":start.isoformat(),"end":end.isoformat(),
                "url":url,"calendarFeedUrl":feed,"proofAccess":"public"}

    async def append_ledger(self, args: JSON) -> JSON:
        sheet = required_id("GOOGLE_SHEET_ID")
        target = os.getenv("GOOGLE_SHEET_RANGE", "Service!A:F")
        row = [public_ref(self.session), args["appliance"], args["slot"], "BOOKED"]
        return await self.write_row(sheet, target, row)

    async def write_row(self, sheet: str, target: str, row: list[str], *, highlight: bool = False) -> JSON:
        sheet_api = f"{SHEETS}/{sheet}"
        title = target.split("!")[0].strip("'")
        metadata = await self.gateway.workspace("GET", sheet_api, params={"fields": "sheets(properties(sheetId,title))"})
        prop = next((s["properties"] for s in metadata.get("sheets", []) if s["properties"].get("title") == title), None)
        if not prop or type(prop.get("sheetId")) is not int:
            raise ToolError("The requested service ledger tab does not exist.")
        gid = prop["sheetId"]
        url = f"{sheet_api}/values"
        response = await self.gateway.workspace("POST", f"{url}/{path_id(target)}:append",
            body={"values": [row]}, params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"})
        updates = response.get("updates", {})
        written = resource_id(updates, "updatedRange")
        address = written.split("!")[-1]
        match = re.fullmatch(r"[A-Z]+(\d+)(?::[A-Z]+\d+)?", address)
        if not match:
            raise ToolError("Sheet accepted a row but its written range needs reconciliation.")
        number = int(match.group(1))
        if highlight:
            await self.gateway.workspace("POST", sheet_api + ":batchUpdate", body={"requests": [{"repeatCell": {
                "range": {"sheetId": gid, "startRowIndex": number - 1, "endRowIndex": number,
                          "startColumnIndex": 0, "endColumnIndex": len(row)},
                "cell": {"userEnteredFormat": {"backgroundColor": {"red": 1, "green": .86, "blue": .70}}},
                "fields": "userEnteredFormat.backgroundColor"}}]})
            styles = await self.gateway.workspace("GET", sheet_api, params={"ranges": written, "includeGridData": "true",
                "fields": "sheets(data(rowData(values(userEnteredFormat/backgroundColor))))"})
            try:
                colors = [v["userEnteredFormat"]["backgroundColor"] for v in styles["sheets"][0]["data"][0]["rowData"][0]["values"]]
                valid = len(colors) >= len(row) and all(float(c.get("red", 0)) >= .99 and .8 < float(c.get("green", 0)) < .9 for c in colors[:len(row)])
            except (KeyError, IndexError, TypeError, ValueError):
                valid = False
            if not valid:
                raise ToolError(f"Escalation appended at {written} but highlight readback is pending.")
        observed = await self.gateway.workspace("GET", f"{url}/{path_id(written)}", params={"valueRenderOption": "UNFORMATTED_VALUE"})
        if updates.get("updatedRows") != 1 or observed.get("values") != [row]:
            raise ToolError(f"Ledger append submitted. Check the returned range {written} before retrying.")
        return {"spreadsheetId": sheet, "updatedRange": written, "rowNumber": number, "row": row,
                "highlighted": highlight, "proofAccess": "public", "url": f"https://docs.google.com/spreadsheets/d/{sheet}/edit#gid={gid}&range={quote(address)}"}

    async def create_service_document(self, args: JSON, *, service_outcome: str = "") -> JSON:
        title = "Service summary · " + public_ref(self.session)
        folder = os.getenv("GOOGLE_SERVICE_DOC_FOLDER_ID") or os.getenv("GOOGLE_DRIVE_SOP_FOLDER_ID")
        policy = None
        if folder:
            if not args.get("appliance") and not service_outcome:
                raise ToolError("A known appliance is required to verify the service policy.")
            if not service_outcome:
                policy = self.context.get("_bookingPolicy") or await booking_policy(self.gateway, args["appliance"])
            created = await self.gateway.workspace("POST", DRIVE, body={"name": title, "parents": [folder],
                "mimeType": "application/vnd.google-apps.document"}, params={"fields": "id"})
            doc_id = resource_id(created, "id")
            text = f"Service reference: {public_ref(self.session)}"
            if service_outcome:
                text += "\nOutcome: " + service_outcome
            else:
                text += "\nAppliance: " + args["appliance"]
            if args.get("slot"):
                text += "\nTechnician visit (IST): " + slot_time(args["slot"]).isoformat()
            elif args.get("issue"):
                text += "\nService complaint received. No specialist visit has been scheduled."
            if policy:
                text += policy_citation(policy)
        else:
            # Private standalone documents are supported for existing operator installations.
            created = await self.gateway.workspace("POST", DOCS, body={"title": title})
            doc_id = resource_id(created, "documentId")
            text = service_outcome or args["summary"]
        device = (self.context.get("_visitOffer") or {}).get("iotDevice") or {}
        if args.get("slot") and device.get("appliance") == args.get("appliance"):
            # Service documents can be link-shared. Include technical evidence without custom room/model labels.
            readings = [f"{device[k]} {unit}" for k, unit in (("powerWatts","W"), ("coilTempC","°C coil"), ("voltageV","V")) if k in device]
            if codes := device.get("faultCodes"):
                readings.append("Fault codes " + ", ".join(codes))
            if readings:
                text += "\nDevice telemetry (" + device["source"] + ", " + str(device["observedAt"]) + "): " + ", ".join(readings)
        url = f"{DOCS}/{path_id(doc_id)}"
        try:
            await self.gateway.workspace("POST", f"{url}:batchUpdate",
                body={"requests": document_requests(text, 1, policy)})
            doc = await self.gateway.workspace("GET", url)
            body = doc.get("body", {})
            if text not in "".join(textual_content(body)) or policy and policy["url"] not in document_links(body):
                raise ToolError("Document text or policy link failed readback.")
            if folder:
                endpoint = f"{DRIVE}/{path_id(doc_id)}/permissions"
                granted = await self.gateway.workspace("POST", endpoint, body={"type": "anyone", "role": "reader", "allowFileDiscovery": False}, params={"fields": "id"})
                permission = await self.gateway.workspace("GET", endpoint + "/" + path_id(resource_id(granted, "id")),
                    params={"fields": "type,role,allowFileDiscovery"})
                if permission.get("type") != "anyone" or permission.get("role") != "reader" or permission.get("allowFileDiscovery"):
                    raise ToolError("Doc link-reader permission failed readback.")
        except ToolError as exc:
            raise ToolError(f"Document {doc_id} exists. Reconcile its content before retrying. {exc}") from exc
        return {"documentId": doc_id, "title": title, "proofAccess": "public" if folder else "private",
                **({"policySource": policy} if policy else {}), "url": f"https://docs.google.com/document/d/{path_id(doc_id)}/edit"}

    async def generate_slides(self, args: JSON) -> JSON:
        deck = slides_from_metrics(args["metrics"])
        fixed_deck = os.getenv("GOOGLE_SLIDES_ID")
        old: JSON = {}
        if fixed_deck:
            identity = required_id("GOOGLE_SLIDES_ID")
            old = await self.gateway.workspace("GET", f"{SLIDES}/{identity}")
        else:
            created = await self.gateway.workspace("POST", SLIDES, body={"title": deck["title"]})
            identity = resource_id(created, "presentationId")
        existing = {p.get("objectId") for p in old.get("slides", [])}
        requests: list[JSON] = []
        for index, page in enumerate(deck["slides"]):
            title_id, body_id = f"vd_title_{index}", f"vd_body_{index}"
            if f"vd_page_{index}" in existing:
                for shape, content in [(title_id, page["title"]), (body_id, "\n".join(page["bullets"]))]:
                    requests.extend([{"deleteText": {"objectId": shape, "textRange": {"type": "ALL"}}},
                                     {"insertText": {"objectId": shape, "text": content}}])
                continue
            requests.append({"createSlide": {"objectId": f"vd_page_{index}",
                "slideLayoutReference": {"predefinedLayout": "TITLE_AND_BODY"}, "placeholderIdMappings": [
                    {"layoutPlaceholder": {"type": "TITLE", "index": 0}, "objectId": title_id},
                    {"layoutPlaceholder": {"type": "BODY", "index": 0}, "objectId": body_id}]}})
            requests.extend([{"insertText": {"objectId": title_id, "text": page["title"]}},
                             {"insertText": {"objectId": body_id, "text": "\n".join(page["bullets"])}}])
        page_ids = [f"vd_page_{i}" for i in range(len(deck["slides"]))]
        if [p.get("objectId") for p in old.get("slides", [])][:len(page_ids)] != page_ids and old:
            # Move managed slides in reverse order to preserve the intended sequence.
            for page_id in reversed(page_ids):
                requests.append({"updateSlidesPosition": {"slideObjectIds": [page_id], "insertionIndex": 0}})
        url = f"{SLIDES}/{path_id(identity)}"
        try:
            update: JSON = {"requests": requests}
            if old.get("revisionId"):
                update["writeControl"] = {"requiredRevisionId": old["revisionId"]}
            await self.gateway.workspace("POST", f"{url}:batchUpdate", body=update)
            presentation = await self.gateway.workspace("GET", url)
            pages = {p["objectId"]: p for p in presentation.get("slides", [])}
            if list(pages)[:len(page_ids)] != page_ids:
                raise ToolError("The report cover and quality slides were not in the expected positions.")
            for index, slide in enumerate(deck["slides"]):
                read = "".join(textual_content(pages.get(f"vd_page_{index}", {})))
                if not all(text in read for text in [slide["title"], *slide["bullets"]]):
                    raise ToolError("Slide content readback did not match.")
        except ToolError as exc:
            raise ToolError(f"Presentation {identity} exists. Reconcile its content before retrying. {exc}") from exc
        return {**deck, "presentationId": identity, "proofAccess": "public" if fixed_deck else "private", "url": f"https://docs.google.com/presentation/d/{path_id(identity)}/edit"}
