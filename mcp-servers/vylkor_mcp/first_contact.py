"""Bind a support-copy audit to one customer-confirmed first-contact receipt."""
from hashlib import sha256
from html.parser import HTMLParser
import json
import re

from .schema import JSON


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.quoted = False

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if text:
            self.parts.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = (dict(attrs).get("class") or "").casefold()
        if tag == "blockquote" or "gmail_quote" in classes:
            self.quoted = True


def receipt_html_proof(html: str) -> str:
    """Zendesk preserves the mail's visible text when sanitizing its HTML."""
    tree = _VisibleText()
    tree.feed(html)
    tree.close()
    if tree.quoted or not tree.parts:
        return ""
    return sha256(json.dumps(tree.parts, ensure_ascii=False).encode()).hexdigest()


def service_solve(audit: JSON, reference: str, integration_id: str, *, field_visit: bool = False) -> bool:
    events = audit.get("events", [])
    return bool(str(audit.get("author_id")) == integration_id and
                (audit.get("via") or {}).get("channel") == "api" and
                any(e.get("type") == "Comment" and e.get("public") is False and
                    e.get("body") == ("Customer verified field visit · " if field_visit else "First-contact fix · ") + reference for e in events) and
                any(e.get("type") in {"Change", "Create"} and e.get("field_name") == "status" and
                    e.get("value") == "solved" for e in events))


def field_receipt_metadata(audit: JSON) -> bool:
    """Zendesk's system actor annotates first public invoices with triage and SLA metrics."""
    via = audit.get("via") or {}
    source = via.get("source") or {}
    events = audit.get("events") or []
    if (str(audit.get("author_id")) != "-1" or any(source.get(k) for k in ("from","to","rel"))
            or not events or any(e.get("type") != "Change" for e in events)):
        return False
    if via.get("channel") == "sla":
        def sla_timer(event: JSON) -> bool:
            native = event.get("via") or {}
            return bool(event.get("field_name") == "first_reply_time" and (
                not native or (isinstance(native,dict) and set(native) <= {"source","current_sla_policy"}
                and native.get("source") == {"rel":"sla_target_change"} and isinstance(native.get("current_sla_policy"),str))))
        return all(sla_timer(e) for e in events)
    return bool(via.get("channel") == "system" and all(not e.get("via") and
                re.fullmatch(r"[1-9][0-9]{0,18}", str(e.get("field_name"))) for e in events))


def support_copy(audit: JSON, reference: str, proof: JSON, *, field_visit: bool = False) -> bool:
    if (audit.get("via") or {}).get("channel") != "email":
        return False
    events = audit.get("events", [])
    comments = [e for e in events if e.get("type") == "Comment"]
    if len(comments) != 1:
        return False
    comment = comments[0]
    if str(comment.get("author_id")) != str(audit.get("author_id")) or reference not in str(comment.get("body", "")):
        return False
    summary_name = reference + "-service-summary.txt"
    if not any(a.get("file_name") == summary_name and a.get("content_type") == "text/plain" for a in comment.get("attachments", [])):
        return False
    # Zendesk may also record a custom status change and send an automatic notification.
    if any(e.get("type") not in {"Comment", "Notification", "NotificationWithCcs"} and
           not (e.get("type") == "Change" and e.get("field_name") in {"status", "custom_status_id"}) and
           not (field_visit and e.get("type") == "Change" and e.get("field_name") == "is_public"
                and e.get("previous_value") == "0" and e.get("value") == "1" and not e.get("via")) for e in events):
        return False
    rfc = (((audit.get("metadata") or {}).get("system") or {}).get("message_id") or "").strip().strip("<>").casefold()
    if "@" not in rfc:
        return False
    if proof.get("rfcMessageIdSha256"):
        return bool(sha256(rfc.encode()).hexdigest() == proof["rfcMessageIdSha256"])
    marker = proof.get("receiptMarker") or ""
    html = comment.get("html_body") or ""
    return bool(re.fullmatch(r"VD-RCPT-[a-f0-9]{64}", marker) and marker in html and
                receipt_html_proof(html) == proof.get("receiptHtmlSha256"))


def changes_to(audit: JSON, previous: str, current: str) -> bool:
    status = [e for e in audit.get("events", []) if e.get("field_name") == "status"]
    return bool(len(status) == 1 and status[0].get("type") == "Change" and
                status[0].get("previous_value") == previous and status[0].get("value") == current and
                not status[0].get("via"))


def only_status_repair(audit: JSON, integration_id: str) -> bool:
    return bool(str(audit.get("author_id")) == integration_id and (audit.get("via") or {}).get("channel") == "api" and
                changes_to(audit, "open", "solved") and all(e.get("type") in {"Notification", "NotificationWithCcs"} or
                (e.get("type") == "Change" and e.get("field_name") in {"status", "custom_status_id"}) for e in audit.get("events", [])))
