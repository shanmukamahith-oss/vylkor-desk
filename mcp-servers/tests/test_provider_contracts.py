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
        if request.url.path.endswith("/freeBusy"):
            return httpx.Response(200, json={"calendars": {"dispatch": {"busy": []}}})
        if request.method == "POST":
            event.update(json.loads(request.content))
            return httpx.Response(200, json=event)
        assert request.url.path.endswith("/" + event["id"])
        return httpx.Response(200, json={**event, "status": "confirmed"})
    receipt = await hub_with(provider).execute("book_dispatch", {"ticketId": "ZD-42", "slot": FUTURE}, SESSION)
    assert receipt["eventId"] == event["id"] and receipt["slot"] == event["start"]["dateTime"]


async def test_calendar_unavailable_blocks_write(workspace):
    def provider(request):
        assert request.url.path.endswith("/freeBusy")
        return httpx.Response(200, json={"calendars": {"dispatch": {"busy": [{"start": FUTURE}]}}})
    with pytest.raises(ToolError, match="availability"):
        await hub_with(provider).execute("book_dispatch", {"ticketId": "ZD-42", "slot": FUTURE}, SESSION)


@pytest.mark.parametrize("match", [True, False])
async def test_sheets_append_requires_matching_readback(match, workspace):
    rows = []
    def provider(request):
        if request.method == "POST":
            assert request.url.params["valueInputOption"] == "RAW"
            rows.extend(json.loads(request.content)["values"])
            return httpx.Response(200, json={"updates": {"updatedRows": 1, "updatedRange": "Service!A2:F2"}})
        assert request.url.path.endswith("Service!A2:F2")
        return httpx.Response(200, json={"values": rows if match else [["unrelated"]]})
    hub = hub_with(provider)
    args = {"ticketId": "ZD-42", "slot": FUTURE, "appliance": "AC", "customer": "=1+1", "cost": 20}
    if match:
        receipt = await hub.execute("append_ledger", args, SESSION)
        assert rows[0] == receipt["row"]
    else:
        with pytest.raises(ToolError, match="Check the returned range"):
            await hub.execute("append_ledger", args, SESSION)


async def test_gmail_scopes_recipient_and_reports_provider_acceptance(workspace):
    messages = []
    def provider(request):
        assert request.url.host == "gmail.googleapis.com"
        messages.append(message_from_bytes(base64.urlsafe_b64decode(json.loads(request.content)["raw"])))
        return httpx.Response(200, json={"id": "gmail-001"})
    hub = hub_with(provider)
    args = {"ticketId": "ZD-42", "slot": FUTURE}
    with pytest.raises(ToolError, match="recipient|Recipient"):
        await hub.execute("send_receipt", {**args, "email": "someone-else@example.invalid"}, SESSION)
    receipt = await hub.execute("send_receipt", args, SESSION)
    assert len(messages) == 1 and messages[0]["To"] == receipt["recipient"] == "approved@example.invalid"
    assert receipt["delivery"] == "accepted-by-gmail"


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


async def test_zendesk_ticket_and_notes_are_session_scoped(monkeypatch):
    monkeypatch.setenv("ZENDESK_SUBDOMAIN", "fixture")
    monkeypatch.setenv("ZENDESK_OAUTH_TOKEN", "fixture")
    record = {}
    note = {}
    def provider(request):
        assert request.url.host == "fixture.zendesk.com"
        if request.url.path.endswith("tickets.json") and request.method == "GET":
            return httpx.Response(200, json={"tickets": []})
        if request.method == "POST":
            record.update(json.loads(request.content)["ticket"], id=42, status="open")
        if request.method == "PUT":
            note.update(json.loads(request.content)["ticket"]["comment"], id=45)
        if request.url.path.endswith("/comments.json"):
            return httpx.Response(200, json={"comments": [note]})
        return httpx.Response(200, json={"ticket": record})
    hub = hub_with(provider)
    ticket = await hub.execute("create_ticket", {"appliance": "AC", "issue": "Cooling", "customer": "Dev"}, SESSION)
    assert ticket["ticketId"] == "ZD-42"
    args = {"ticketId": ticket["ticketId"], "note": "Escalated"}
    with pytest.raises(ToolError, match="does not belong"):
        await hub.execute("update_ticket", args, "other-session")
    result = await hub.execute("update_ticket", args, SESSION)
    assert result["noteId"] == "45" and result["private"]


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
    args = {"ticketId": "ZD-42", "summary": "Confirmed visit."}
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
    assert result["presentationId"] == "deck1" and len(result["slides"]) == len(slides) == 3


async def test_transport_failure_never_retries_mutation(workspace):
    attempts = []
    def provider(request):
        attempts.append(request.method)
        raise httpx.ReadTimeout("simulated uncertain write", request=request)
    with pytest.raises(ToolError, match="Reconcile submitted writes"):
        await hub_with(provider).execute("send_receipt", {"ticketId": "ZD-42", "slot": FUTURE}, SESSION)
    assert attempts == ["POST"]
