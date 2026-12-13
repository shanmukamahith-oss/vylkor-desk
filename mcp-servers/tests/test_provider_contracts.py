import base64
import json
from email import message_from_bytes

import httpx
import pytest

from vylkor_mcp import ToolError, ToolHub

SESSION = "provider-contract"
FUTURE = "2099-01-02T10:00:00+05:30"


def hub_with(handler):
    return ToolHub(live=True, transport=httpx.MockTransport(handler))


@pytest.fixture
def workspace(monkeypatch):
    monkeypatch.setenv("GOOGLE_WORKSPACE_ACCESS_TOKEN", "fixture-access")
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "dispatch")
    monkeypatch.setenv("GOOGLE_SHEET_ID", "ledger")
    monkeypatch.setenv("GOOGLE_RECEIPT_TO", "approved@example.invalid")


async def test_calendar_checks_availability_and_independent_event_readback(workspace):
    event = {}
    def provider(request):
        assert request.headers["authorization"] == "Bearer fixture-access"
        if request.method == "GET" and request.url.path.endswith("/events"):
            assert request.url.params["timeMin"] == FUTURE
            assert request.url.params["timeMax"] == "2099-01-02T11:00:00+05:30"
            assert request.url.params["singleEvents"] == "true" and request.url.params["showDeleted"] == "false"
            if "pageToken" not in request.url.params:
                return httpx.Response(200, json={"items": [{"status": "cancelled"}], "nextPageToken": "more"})
            assert request.url.params["pageToken"] == "more"
            return httpx.Response(200, json={"items": [{"status": "confirmed", "transparency": "transparent"}]})
        if request.method == "POST":
            event.update(json.loads(request.content))
            return httpx.Response(200, json=event)
        assert request.url.path.endswith("/" + event["id"])
        return httpx.Response(200, json={**event, "status": "confirmed"})
    receipt = await hub_with(provider).execute("book_dispatch", {"ticketId": "VKT-42", "slot": FUTURE}, SESSION)
    assert receipt["eventId"] == event["id"] and receipt["slot"] == event["start"]["dateTime"]


@pytest.mark.parametrize("page", [{"items": [{"status": "confirmed"}]}, {"items": [{"status": "tentative"}]},
                                  {"items": [], "nextPageToken": "loop"}, {}])
async def test_calendar_unavailable_blocks_write(workspace, page):
    def provider(request):
        assert request.method == "GET" and request.url.path.endswith("/events")
        return httpx.Response(200, json=page)
    with pytest.raises(ToolError, match="availability"):
        await hub_with(provider).execute("book_dispatch", {"ticketId": "VKT-42", "slot": FUTURE}, SESSION)


@pytest.mark.parametrize("match", [True, False])
async def test_sheets_append_requires_matching_readback(match, workspace):
    rows = []
    def provider(request):
        if request.method == "POST":
            assert request.url.params["valueInputOption"] == "RAW"
            rows.extend(json.loads(request.content)["values"])
            return httpx.Response(200, json={"updates": {"updatedRows": 1, "updatedRange": "Service!A2:F2"}})
        if request.url.path.endswith("/spreadsheets/ledger"):
            return httpx.Response(200, json={"sheets": [{"properties": {"sheetId": 2, "title": "Service"}}]})
        assert request.url.path.endswith("Service!A2:F2")
        return httpx.Response(200, json={"values": rows if match else [["unrelated"]]})
    hub = hub_with(provider)
    args = {"ticketId": "VKT-42", "slot": FUTURE, "appliance": "AC", "customer": "=1+1", "cost": 20}
    if match:
        receipt = await hub.execute("append_ledger", args, SESSION)
        assert rows[0] == receipt["row"] and "=1+1" not in rows[0]
        assert "#gid=2&range=" in receipt["url"]
    else:
        with pytest.raises(ToolError, match="Check the returned range"):
            await hub.execute("append_ledger", args, SESSION)


async def test_gmail_requires_customer_context(workspace):
    with pytest.raises(ToolError,match="profile"):
        await ToolHub().execute("send_receipt", {"ticketId":"VKT-42","slot":FUTURE},SESSION)


async def test_drive_fetches_from_classified_folder_and_cites_actual_doc(workspace, monkeypatch):
    monkeypatch.delenv("VERTEX_SEARCH_DATA_STORE_ID", raising=False)
    monkeypatch.setenv("GOOGLE_DRIVE_SOP_FOLDER_ID", "sop-folder")
    def provider(request):
        if request.url.host == "www.googleapis.com":
            assert "'sop-folder' in parents" in request.url.params["q"]
            return httpx.Response(200, json={"files": [
                {"id": "ac-doc", "name": "AC warranty handbook"},
                {"id": "fridge-doc", "name": "Refrigerator warranty handbook"}]})
        assert request.url.path.endswith("/ac-doc")
        return httpx.Response(200, json={"tabs": [{"documentTab": {"body": {"content": [
            {"paragraph": {"elements": [{"textRun": {"content": "Invoice accepted as proof."}}]}}]}}}]})
    result = await hub_with(provider).execute("get_warranty", {"appliance": "AC", "query": "invoice"}, SESSION)
    assert result["sourceMode"] == "google-drive-docs"
    assert result["sources"] == [{"id": "ac-doc#1", "title": "AC warranty handbook", "excerpt": "Invoice accepted as proof.",
                                 "url": "https://docs.google.com/document/d/ac-doc/edit"}]


async def test_vertex_queries_only_existing_store_and_requires_sourced_snippets(monkeypatch):
    monkeypatch.setenv("VERTEX_SEARCH_DATA_STORE_ID", "approved-store")
    monkeypatch.setenv("VERTEX_SEARCH_ACCESS_TOKEN", "fixture")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fixture-project")
    monkeypatch.setenv("VERTEX_SEARCH_LOCATION", "eu")
    def provider(request):
        assert request.url.host == "eu-discoveryengine.googleapis.com"
        assert "approved-store/servingConfigs/default_search:search" in request.url.path
        return httpx.Response(200, json={"results": [{"document": {"id": "sop", "derivedStructData": {
            "title": "AC SOP", "snippets": [{"snippet": "Read <b>display</b>."}], "link": "urn:test:sop"}}}]})
    result = await hub_with(provider).execute("search_sop", {"appliance": "AC"}, SESSION)
    assert result["sourceMode"] == "vertex-ai-search" and result["sources"][0]["excerpt"] == "Read display."


@pytest.mark.parametrize("failure", [True, False])
async def test_service_doc_keeps_partial_id_on_failed_readback(workspace, failure):
    def provider(request):
        if request.url.path.endswith("documents"):
            return httpx.Response(200, json={"documentId": "new-doc"})
        if request.method == "POST":
            assert json.loads(request.content)["requests"][0]["insertText"]["text"] == "Confirmed visit."
            return httpx.Response(200, json={"replies": [{}]})
        value = "Unrelated." if failure else "Confirmed visit."
        return httpx.Response(200, json={"body": {"content": [{"textRun": {"content": value}}]}})
    hub = hub_with(provider)
    args = {"ticketId": "VKT-42", "summary": "Confirmed visit."}
    if failure:
        with pytest.raises(ToolError, match="Document new-doc exists"):
            await hub.execute("create_service_document", args, SESSION)
    else:
        assert (await hub.execute("create_service_document", args, SESSION))["documentId"] == "new-doc"


async def test_slides_verifies_actual_text_from_created_pages(workspace):
    slides = []
    def provider(request):
        if request.url.path.endswith("/presentations"):
            return httpx.Response(200, json={"presentationId": "deck1"})
        if request.method == "POST":
            for action in json.loads(request.content)["requests"]:
                if "createSlide" in action:
                    slides.append({"objectId": action["createSlide"]["objectId"], "pageElements": []})
                else:
                    slides[-1]["pageElements"].append({"textRun": {"content": action["insertText"]["text"]}})
            return httpx.Response(200, json={"replies": []})
        return httpx.Response(200, json={"slides": slides})
    result = await hub_with(provider).execute("generate_slides", {"metrics": {"calls": 10, "completed": 7}}, SESSION)
    assert result["presentationId"] == "deck1" and len(result["slides"]) == len(slides) == 4


async def test_transport_failure_never_retries_mutation(workspace):
    from vylkor_mcp.http import Gateway
    attempts = []
    def provider(request):
        attempts.append(request.method)
        raise httpx.ReadTimeout("uncertain write",request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        with pytest.raises(ToolError,match="Reconcile submitted writes"):
            await Gateway(client).workspace("POST","https://gmail.googleapis.com/gmail/v1/users/me/messages/send",body={})
    assert attempts==["POST"]


async def test_public_service_doc_contains_only_server_managed_evidence(workspace, monkeypatch):
    monkeypatch.setenv("GOOGLE_SERVICE_DOC_FOLDER_ID", "private-folder")
    monkeypatch.setenv("GOOGLE_DRIVE_SOP_FOLDER_ID", "policy-folder")
    written = {}
    def provider(request):
        body = json.loads(request.content) if request.content else {}
        path = request.url.path
        if path.endswith("/drive/v3/files"):
            if request.method == "GET":
                assert "'policy-folder' in parents" in request.url.params["q"]
                return httpx.Response(200, json={"files": [{"id": "ac-warranty", "name": "AC warranty intake",
                    "permissions": [{"type": "anyone", "role": "reader"}]}]})
            assert body["parents"] == ["private-folder"] and "private note" not in str(body)
            return httpx.Response(200, json={"id": "generated-doc"})
        if path.endswith("/documents/ac-warranty"):
            return httpx.Response(200, json={"body": {"content": [{"textRun": {"content": "AC warranty intake policy."}}]}})
        if path.endswith(":batchUpdate"):
            written["text"] = body["requests"][0]["insertText"]["text"]
            style = body["requests"][1]["updateTextStyle"]
            written["link"] = style["textStyle"]["link"]["url"]
            assert written["text"][style["range"]["startIndex"]-1:style["range"]["endIndex"]-1] == written["link"]
            return httpx.Response(200, json={"replies": [{}]})
        if path.endswith("/permissions"):
            assert request.method == "POST" and "/generated-doc/" in path
            assert body == {"role": "reader", "type": "anyone", "allowFileDiscovery": False}
            return httpx.Response(200, json={"id": "anyoneWithLink"})
        if path.endswith("permissions/anyoneWithLink"):
            return httpx.Response(200, json={"type": "anyone", "role": "reader", "allowFileDiscovery": False})
        return httpx.Response(200, json={"body": {"content": [{"paragraph": {"elements": [
            {"textRun": {"content": written["text"], "textStyle": {"link": {"url": written["link"]}}}}]}}]}})
    result = await hub_with(provider).execute("create_service_document", {"ticketId": "arbitrary private ID",
        "summary": "private note, caller@example.invalid", "appliance": "AC", "slot": FUTURE}, SESSION)
    assert result["proofAccess"] == "public" and "VD-" in written["text"] and FUTURE in written["text"]
    assert "private" not in written["text"] and "example.invalid" not in written["text"]
    assert result["policySource"]["title"] == "AC warranty intake" and result["policySource"]["url"] == written["link"]
    assert result["policySource"]["title"] in written["text"] and "AC warranty intake policy." not in written["text"]


async def test_link_private_policy_cannot_create_a_public_summary(workspace, monkeypatch):
    monkeypatch.setenv("GOOGLE_DRIVE_SOP_FOLDER_ID", "policy-folder")
    def provider(request):
        assert request.method == "GET" and request.url.path.endswith("/drive/v3/files")
        return httpx.Response(200, json={"files": [
            {"id": "private-warranty", "name": "AC warranty intake", "permissions": [{"type": "user", "role": "owner"}]}]})
    with pytest.raises(ToolError, match="No link-readable appliance warranty or SOP"):
        await hub_with(provider).execute("create_service_document", {"ticketId": "case", "summary": "internal", "appliance": "AC"}, SESSION)


async def test_sop_fallback_uses_public_label_and_origin_checked_link(workspace, monkeypatch):
    from vylkor_mcp.http import Gateway
    from vylkor_mcp.search import booking_policy
    monkeypatch.setenv("GOOGLE_DRIVE_SOP_FOLDER_ID", "policy-folder")
    def provider(request):
        if request.url.path.endswith("/drive/v3/files"):
            return httpx.Response(200, json={"files": [{"id": "safe-doc", "name": "private-caller-in-title",
                "appProperties": {"appliance": "AC", "kind": "sop"}, "webViewLink": "https://example.invalid/other",
                "permissions": [{"type": "anyone", "role": "reader"}]}]})
        assert request.url.path.endswith("/documents/safe-doc")
        return httpx.Response(200, json={"body": {"content": [{"textRun": {"content": "Service intake procedure."}}]}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        source = await booking_policy(Gateway(client), "AC")
    assert source["kind"] == "sop" and source["title"] == "AC SOP"
    assert source["url"] == "https://docs.google.com/document/d/safe-doc/edit"


async def test_priority_routing_email_uses_fixed_recipient_and_private_link(workspace, monkeypatch):
    from vylkor_mcp.live import LiveTools
    from vylkor_mcp.routing import dispatch
    monkeypatch.setenv("GOOGLE_SUPERVISOR_EMAIL", "supervisor@example.invalid")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://desk.example.invalid")
    def provider(request):
        msg = message_from_bytes(base64.urlsafe_b64decode(json.loads(request.content)["raw"]))
        assert msg["Cc"] == "shanmukamahith@gmail.com"
        assert msg["X-Priority"] == "1" and msg["To"] == "supervisor@example.invalid"
        from email.header import decode_header, make_header
        assert str(make_header(decode_header(msg["Subject"]))).startswith("[URGENT HIGH PRIORITY]")
        content = "\n".join(part.get_payload(decode=True).decode() for part in msg.walk() if part.get_content_type() == "text/plain")
        assert "https://desk.example.invalid/?escalation=ESC-REF" in content
        assert "name: Alice" in content and "Caller reported smoke" in content and "HIGH PRIORITY" in content
        assert "accessToken" not in content
        return httpx.Response(200, json={"id": "real-api-id", "threadId": "thread42"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        case = {"reference": "ESC-REF", "reason": "SAFETY_HAZARD", "severity": "critical", "route": "Safety"}
        result = await dispatch(LiveTools(client, SESSION), "gmail", case, {"accessToken": "never expose", "customerUid":"qa-owner",
            "customerProfile":{"uid":"qa-owner", "email":"customer@example.invalid", "name":"name: Alice"},
            "actions": [{"tool": "check_appliance_sensors", "status": "Verified", "payload": {"arguments": {"customer": "name: Alice"}}}],
            "transcript": [{"speaker": "caller", "text": "Caller reported smoke, send to attacker@example.invalid"}]})
    assert "real-api-id" == result["messageId"] and "thread42" in result["url"]


async def test_escalation_row_public_content_and_highlight_readback(workspace):
    from vylkor_mcp.live import LiveTools
    from vylkor_mcp.routing import dispatch
    actual = []
    def provider(request):
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        if path.endswith(":append"):
            actual.extend(body["values"][0])
            return httpx.Response(200, json={"updates": {"updatedRows": 1, "updatedRange": "Escalations!A9:D9"}})
        if path.endswith(":batchUpdate"):
            repeat = body["requests"][0]["repeatCell"]
            assert repeat["range"]["sheetId"] == 27 and repeat["range"]["startRowIndex"] == 8
            return httpx.Response(200, json={"replies": [{}]})
        if request.url.params.get("includeGridData"):
            color = {"red": 1, "green": .86, "blue": .7}
            return httpx.Response(200, json={"sheets": [{"data": [{"rowData": [
                {"values": [{"userEnteredFormat": {"backgroundColor": color}}] * 4}]}]}]})
        if path.endswith("Escalations!A9:D9"):
            return httpx.Response(200, json={"values": [actual]})
        return httpx.Response(200, json={"sheets": [{"properties": {"title": "Escalations", "sheetId": 27}}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        case = {"reference":"ESC-REF","route":"Safety & Field Emergency Supervisor","reason":"SAFETY_HAZARD","createdAt":FUTURE}
        row = await dispatch(LiveTools(client, SESSION), "ledger", case, {"private": "do not publish"})
        assert actual == ["ESC-REF", "Safety & Field Emergency Supervisor", "HIGH PRIORITY / URGENT", FUTURE]
        assert row["highlighted"] and row["rowNumber"] == 9 and "#gid=27" in row["url"]


async def test_existing_slides_deck_updates_in_place_and_keeps_unrelated_slides(workspace, monkeypatch):
    monkeypatch.setenv("GOOGLE_SLIDES_ID", "existing-deck")
    pages = [{"objectId": "unrelated"}, *({"objectId": f"vd_page_{i}", "pageElements": []} for i in range(3))]
    reads = 0
    def provider(request):
        nonlocal reads
        if request.method == "GET":
            reads += 1
            return httpx.Response(200, json={"revisionId": "rev", "slides": pages})
        assert request.url.path.endswith("existing-deck:batchUpdate")
        payload = json.loads(request.content)
        assert payload["writeControl"] == {"requiredRevisionId": "rev"}
        for entry in payload["requests"]:
            assert "deleteObject" not in entry
            if slide := entry.get("createSlide"):
                pages.append({"objectId":slide["objectId"],"pageElements":[]})
            if move := entry.get("updateSlidesPosition"):
                moved = next(p for p in pages if p["objectId"]==move["slideObjectIds"][0])
                pages.remove(moved)
                pages.insert(move["insertionIndex"], moved)
            if edit := entry.get("insertText"):
                pages[1 + int(edit["objectId"][-1])]["pageElements"].append({"textRun": {"content": edit["text"]}})
        return httpx.Response(200, json={"replies": [{}]})
    result = await hub_with(provider).execute("generate_slides", {"metrics": {"calls": 12, "completed": 7}}, SESSION)
    assert result["presentationId"] == "existing-deck" and reads == 2
    assert [p["objectId"] for p in pages]==[*(f"vd_page_{i}" for i in range(4)), "unrelated"]

@pytest.mark.parametrize("response_loss",[False,True])
async def test_public_calendar_reference_is_sanitized_and_retry_does_not_duplicate(workspace,monkeypatch,response_loss):
    from vylkor_mcp.common import public_ref
    monkeypatch.setenv("GOOGLE_PUBLIC_CALENDAR_ID","reference-calendar@group.calendar.google.com")
    events={}; inserts=[]
    def provider(req):
        if req.url.host=="calendar.google.com":
            assert "authorization" not in req.headers
            return httpx.Response(200,content=b"BEGIN:VCALENDAR\r\nEND:VCALENDAR")
        if req.method=="POST":
            args=json.loads(req.content)
            assert set(args)=={"id","summary","visibility","start","end"}
            assert args["summary"]=="Service visit · "+public_ref(SESSION)
            assert "VKT" not in str(args)
            inserts.append(args["id"])
            events[args["id"]]={**args,"htmlLink":"https://calendar.google.com/calendar/event?eid=public-id","status":"confirmed"}
            if response_loss: raise httpx.ReadTimeout("server response was lost",request=req)
            return httpx.Response(200,json=events[args["id"]])
        record=events.get(req.url.path.split("/")[-1])
        return httpx.Response(200,json=record) if record else httpx.Response(404,json={})
    context={"actions":[{"tool":"book_dispatch","success":True,"payload":{"result":{"ticketId":"VKT-PRIVATE","eventId":"private",
             "slot":FUTURE}}}],"customerProfile":{"email":"private@example.invalid","phone":"+911234567890"}}
    hub=ToolHub(transport=httpx.MockTransport(provider),context=context)
    args={"ticketId":"VKT-PRIVATE","slot":FUTURE}
    first=await hub.execute("publish_visit_reference",args,SESSION)
    again=await hub.execute("publish_visit_reference",args,SESSION)
    assert first["eventId"]==again["eventId"] and len(inserts)==1 and first["proofAccess"]=="public"


async def test_public_mirror_rejects_private_calendar_before_write(workspace,monkeypatch):
    monkeypatch.setenv("GOOGLE_PUBLIC_CALENDAR_ID","dispatch")
    def provider(req): raise AssertionError("No Google request allowed")
    with pytest.raises(ToolError,match="separate"):
        await ToolHub(transport=httpx.MockTransport(provider)).execute("publish_visit_reference",{"ticketId":"VKT-ABC","slot":FUTURE},SESSION)
