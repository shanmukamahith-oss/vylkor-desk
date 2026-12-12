from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest

from vylkor_mcp import mail
from vylkor_mcp.first_contact import receipt_html_proof
from vylkor_mcp.zendesk import Zendesk, _RevisionConflict


REF = "VKT-0123456789ABCD"
CUSTOMER = "judge@example.invalid"
MARKER = "VD-RCPT-" + "a" * 64
HTML = f"<h1>Vylkor Desk</h1><p>First-contact fix · {REF}</p><p>{MARKER}</p>"
BINDING = {"zendeskTenant": "test", "zendeskExternalId": REF, "zendeskTicketId": "42"}
PROOF = {"delivery": "accepted-by-gmail", "messageId": "gmail-resource", "zendeskTicketId": "42",
         "receiptMarker": MARKER, "receiptHtmlSha256": receipt_html_proof(HTML)}


def change(old, new):
    return {"type": "Change", "field_name": "status", "previous_value": old, "value": new}


def audit(n, author, channel, events):
    return {"id": n, "author_id": author, "ticket_id": 42, "created_at": f"2026-01-01T00:00:0{n}Z",
            "via": {"channel": channel}, "events": events}


def solve():
    return audit(1, 7, "api", [{"type": "Comment", "public": False, "body": "First-contact fix · " + REF}, change("open", "solved")])


def receipt():
    row = audit(2, 9, "email", [{"type": "Comment", "author_id": 9, "body": REF, "html_body": HTML,
            "attachments": [{"file_name": REF + "-service-summary.txt", "content_type": "text/plain"}]}, change("solved", "open")])
    row["metadata"] = {"system": {"message_id": "<native@mail.gmail.com>"}}
    return row


class Provider(Zendesk):
    def __init__(self):
        self.tenant = "test"
        self.row = {"external_id": REF, "id": 42, "requester_id": 8, "status": "open", "updated_at": "stamp",
                    "tags": ["vylkor-desk", "service-call-completed", "first-contact-fix"]}
        self.audits = [solve(), receipt()]
        self.puts = []
        self.conflict = False

    async def _request(self, method, path, **kwargs):
        if method == "PUT":
            self.puts.append(kwargs["body"])
            if self.conflict:
                raise _RevisionConflict("concurrent change")
            self.row["status"] = "solved"
            self.audits.append(audit(3, 7, "api", [change("open", "solved")]))
            return {}
        assert method == "GET"
        if path == "tickets/42.json":
            return {"ticket": deepcopy(self.row)}
        if path == "tickets/42/audits.json":
            return {"audits": deepcopy(self.audits)}
        users = {"users/me.json": (7, "admin", "admin@example.invalid"), "users/8.json": (8, "end-user", CUSTOMER),
                 "users/9.json": (9, "end-user", mail.OPERATIONS_CC)}
        user, role, email = users[path]
        return {"user": {"id": user, "role": role, "email": email}}

    async def run(self, proof=PROOF, **kwargs):
        return await self.reconcile_first_contact(BINDING, CUSTOMER, REF, proof, **kwargs)


async def test_native_copy_then_status_only_once():
    p = Provider()
    assert (await p.run(dry_run=True))["state"] == "would_restore"
    assert not p.puts
    assert (await p.run())["state"] == (await p.run())["state"] == "solved"
    assert p.puts == [{"ticket": {"status": "solved", "safe_update": True, "updated_stamp": "stamp"}}]


async def test_pending_pre_ingestion_and_provider_conflict():
    p = Provider()
    p.audits.pop()
    p.row["status"] = "solved"
    assert (await p.run())["state"] == "waiting_for_support_copy"
    p.audits.append(receipt())
    p.row["status"] = "open"
    p.conflict = True
    with pytest.raises(_RevisionConflict):
        await p.run()
    assert len(p.puts) == 1


@pytest.mark.parametrize("edit", ["quoted", "quoted-owner", "manual-assign", "requester", "subject-only", "other-attachment",
                                  "extra-status-rule", "previous-solve", "nonservice-author", "changed-html", "operator-after-copy"])
async def test_external_edit_is_protected(edit):
    p = Provider()
    copy = p.audits[-1]; comment = copy["events"][0]
    if edit in {"quoted", "quoted-owner"}:
        if edit == "quoted":
            copy["author_id"] = comment["author_id"] = 8
        comment["html_body"] = f'<blockquote class="gmail_quote">{HTML}</blockquote>'
    elif edit == "manual-assign":
        copy["events"].append({"type": "Change", "field_name": "group_id", "value": 88})
    elif edit == "requester":
        p.row["requester_id"] = 9
    elif edit == "subject-only":
        comment["html_body"] = f"<p>{MARKER}</p>"
    elif edit == "other-attachment":
        comment["attachments"][0]["file_name"] = "another.txt"
    elif edit == "extra-status-rule":
        copy["events"][1]["via"] = {"channel": "rule"}
    elif edit == "previous-solve":
        p.audits[0]["events"][0]["body"] = "Solved by agent"
    elif edit == "nonservice-author":
        copy["author_id"] = comment["author_id"] = 8
    elif edit == "changed-html":
        comment["html_body"] = "<p>Please reopen</p>" + HTML
    else:
        p.audits.append(audit(3, 7, "web", [{"type": "Comment", "public": False, "body": "Operator review"}]))
    assert (await p.run())["state"] == "protected_external_edit"
    assert not p.puts


async def test_actual_rfc_binding_for_legacy_messages():
    p = Provider()
    proof = {k:v for k,v in PROOF.items() if k not in {"receiptMarker", "receiptHtmlSha256"}}
    proof["rfcMessageIdSha256"] = sha256(b"native@mail.gmail.com").hexdigest()
    assert (await p.run(proof, dry_run=True))["state"] == "would_restore"
    proof["rfcMessageIdSha256"] = sha256(b"different@mail.gmail.com").hexdigest()
    assert (await p.run(proof))["state"] == "protected_external_edit"
    assert not p.puts


async def test_fcr_mime_and_verified_send_proof_share_the_unique_marker(monkeypatch):
    for name in ("GOOGLE_SHEET_ID", "GOOGLE_PROOF_FOLDER_ID", "GOOGLE_SLIDES_ID"):
        monkeypatch.setenv(name, "test-document-id")
    for name in ("ZENDESK_SUBDOMAIN", "ZENDESK_OAUTH_CLIENT_ID", "ZENDESK_OAUTH_CLIENT_SECRET"):
        monkeypatch.setenv(name, "test")
    sent = []
    async def thread(*args):
        return mail.ZendeskThread("test", "42", "ticket-code")
    async def send(_, msg):
        sent.append(msg)
        return {"delivery": "accepted-by-gmail", "messageId": "opaque"}
    monkeypatch.setattr(Zendesk, "mail_thread", thread)
    monkeypatch.setattr(mail, "send_message", send)
    case = {"reason": "SERVICE_COMPLETE", "reference": REF, "route": "Customer Service", "outcome": "First-contact fix",
            "dispatches": [{"name": "zendesk", "reason": "SERVICE_COMPLETE", "success": True, "data": {
                **BINDING, "routingVerified": True, "customerUrl": "https://test.zendesk.com/hc/requests/42"}}]}
    ctx = {"_fixed": True, "customerUid": "abc", "customerProfile": {"uid": "abc", "name": "Test", "email": CUSTOMER}}
    out = await mail.send_customer_escalation(SimpleNamespace(client=None), "test-session", case, ctx)
    msg, = sent
    marker = out["receiptMarker"]
    assert marker.startswith("VD-RCPT-") and marker in msg.get_body(("plain",)).get_content()
    assert marker in next(msg.iter_attachments()).get_content()
    html = msg.get_body(("html",)).get_content()
    assert marker in html and receipt_html_proof(html) == out["receiptHtmlSha256"]


@pytest.mark.parametrize("intervening", ["native", "human", "routing", "private_change", "external_rule"])
async def test_field_invoice_first_public_copy_and_internal_metrics(intervening):
    p = Provider()
    p.row["tags"] = ["vylkor-desk","vylkor-field-completed"]
    p.audits[0]["events"][0]["body"] = "Customer verified field visit · " + REF
    public = {"type":"Change","field_name":"is_public","previous_value":"0","value":"1"}
    p.audits[1]["events"].append(public)
    system = audit(3,-1,"system",[{"type":"Change","field_name":"112233445566","value":"triaged"}])
    sla = audit(4,-1,"sla",[{"type":"Change","field_name":"first_reply_time","value":"updated",
                            "via":{"source":{"rel":"sla_target_change"},"current_sla_policy":"First response"}}])
    p.audits.extend((system,sla))
    if intervening == "human":
        p.audits.append(audit(5,7,"web",[{"type":"Comment","body":"Please keep this issue open."}]))
    elif intervening == "routing":
        system["events"][0]["field_name"] = "group_id"
    elif intervening == "private_change":
        public["value"],public["previous_value"] = "0","1"
    elif intervening == "external_rule":
        system["via"]["source"] = {"rel":"rule"}
    result = await p.reconcile_customer_receipt(BINDING,CUSTOMER,REF,PROOF,field_visit=True)
    assert result["state"] == ("solved" if intervening=="native" else "protected_external_edit")
    assert len(p.puts) == int(intervening=="native")
