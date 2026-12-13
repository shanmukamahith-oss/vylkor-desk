"""A support copy may reset an urgent assignment, and later staff changes take precedence."""
import httpx
import pytest

from vylkor_mcp.first_contact import receipt_html_proof
from vylkor_mcp.mail import OPERATIONS_CC
from vylkor_mcp.zendesk import GROUP_TAG, Zendesk


@pytest.mark.parametrize("scenario,expected", [
    ("own_copy", "assigned"), ("manual_assignment", "protected_external_edit"),
    ("wrong_sender", "protected_external_edit"), ("no_copy_yet", "waiting_for_support_copy"),
])
async def test_urgent_group_repair_only_undoes_verified_email(scenario, expected, monkeypatch):
    for key, value in {"ZENDESK_SUBDOMAIN":"tenant", "ZENDESK_OAUTH_CLIENT_ID":"client", "ZENDESK_OAUTH_CLIENT_SECRET":"secret"}.items():
        monkeypatch.setenv(key,value)
    ref = "ESC-0123456789AB"
    case = {"reason":"TECHNICAL_SPECIALIST", "route":"Technical Specialist Priority Desk", "reference":ref}
    html = "<p>Urgent support acknowledgement "+ref+"</p>"
    receipt = {"messageId":"admitted-by-gmail", "delivery":"accepted-by-gmail", "zendeskTicketId":"12", "receiptHtmlSha256":receipt_html_proof(html)}
    binding = {"zendeskTicketId":"12", "zendeskExternalId":ref, "zendeskTenant":"tenant", "route":case["route"], "groupId":101}
    copy = {"id":41, "author_id":76, "via":{"channel":"email"}, "created_at":"2026-01-01T00:00:01Z", "events":[
        {"type":"Comment", "html_body":html, "body":ref, "author_id":76},
        {"type":"Change", "field_name":"group_id", "previous_value":"101", "value":"102"}]}
    audits = [] if scenario == "no_copy_yet" else [copy]
    if scenario == "manual_assignment":
        audits.append({"id":42, "author_id":55, "via":{"channel":"web"}, "created_at":"2026-01-01T00:00:02Z",
                       "events":[{"type":"Change","field_name":"group_id", "previous_value":"107","value":"102"}]})
    group = 102
    writes = []
    async def dispatch(self, method, path, **kwargs):
        nonlocal group
        if path == "tickets/12/audits.json":
            return {"audits":audits}
        if path.startswith("users/"):
            email = "caller@example.invalid" if path == "users/75.json" else OPERATIONS_CC if scenario != "wrong_sender" else "different@example.invalid"
            return {"user":{"id":75 if path=="users/75.json" else 76, "email":email}}
        if path == "groups/102.json":
            return {"group":{"id":102, "default":True}}
        assert path == "tickets/12.json"
        if method == "PUT":
            writes.append(kwargs["body"])
            assert kwargs["body"] == {"ticket":{"group_id":101, "safe_update":True, "updated_stamp":"current"}}
            group=101
        return {"ticket":{"id":12,"external_id":ref,"status":"open","priority":"urgent","requester_id":75,
                          "updated_at":"current","group_id":group,"tags":["vylkor-desk",GROUP_TAG[case["reason"]]]}}
    monkeypatch.setattr(Zendesk,"_request",dispatch)
    async with httpx.AsyncClient() as client:
        result = await Zendesk(client).reconcile_urgent_group(binding,case,"caller@example.invalid",receipt)
        assert result["state"] == expected
        assert len(writes) == int(scenario == "own_copy")
