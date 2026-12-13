"""Private operational mail sent with Vylkor's existing Google Workspace grant."""
from __future__ import annotations

import os
import re
from email.message import EmailMessage

import httpx

from hashlib import sha256
from vylkor_mcp.common import ToolError
from vylkor_mcp.first_contact import receipt_html_proof
from vylkor_mcp.http import Gateway
from vylkor_mcp.mail import OPERATIONS_CC, format_receipt, mailbox, message_headers, send_message
from .storage import Doc


def portal() -> str:
    return os.environ["PUBLIC_BASE_URL"].rstrip("/")


def portal_links() -> list[tuple[str, str]]:
    us = os.getenv("US_HOTLINE_NUMBER", "+12182709087")
    india = os.getenv("INDIA_HOTLINE_NUMBER", "")
    return [(name, "tel:" + number) for name, raw in (("US hotline", us), ("India hotline", india))
            if (number := re.sub(r"[^+\d]", "", raw)) and re.fullmatch(r"\+[1-9]\d{7,14}", number)]


async def send(email: str, subject: str, message_id: str, intro: str, fields: list[tuple[str, str]],
               links: list[tuple[str, str]], *, ics: bytes | None = None, primary: tuple[str, str] | None = None,
               binding: Doc | None = None, invoice: bool = False, optional_thread: bool = False) -> Doc:
    thread = None
    if binding and binding.get("zendeskTicketId"):
        from vylkor_mcp.zendesk import Zendesk, ZendeskAccessUnavailable, enabled
        if enabled():
            try:
                async with httpx.AsyncClient(timeout=12) as client:
                    thread = await Zendesk(client).mail_thread(binding,email,binding.get("zendeskExternalId", ""))
            except ZendeskAccessUnavailable:
                pass
            except (ToolError, httpx.RequestError):
                # A written staff update can use its verified local ticket if the Zendesk thread cannot be confirmed.
                if not optional_thread:
                    raise
    message = EmailMessage()
    message_headers(message, email, subject, message_id, thread)
    tenant = os.getenv("ZENDESK_SUBDOMAIN", "").strip() or "hcltechnologies-17985"
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", tenant):
        raise ValueError("Invalid support tenant.")
    if "Cc" in message:
        del message["Cc"]
    message["Cc"] = [mailbox(OPERATIONS_CC), mailbox(f"support@{tenant}.zendesk.com")]
    proof: Doc = {}
    if invoice and binding and thread:
        reference = binding["zendeskExternalId"]
        marker = "VD-RCPT-" + sha256(("service invoice|" + message_id + "|" + email).encode()).hexdigest()
        fields = [*fields, ("Receipt verification",marker)]
        proof = {"receiptMarker":marker,"zendeskTicketId":thread.number}
    summary = format_receipt(message, intro, fields, links, thread, primary)
    if binding and (proof or thread and binding.get("priority") == "urgent"):
        html = message.get_body(preferencelist=("html",))
        if html is None:
            raise ValueError("Invoice HTML is unavailable.")
        proof["receiptHtmlSha256"] = receipt_html_proof(str(html.get_content()))
        if thread:
            proof["zendeskTicketId"] = thread.number
        if invoice:
            message.add_attachment(summary,subtype="plain",charset="utf-8",filename=binding["zendeskExternalId"]+"-service-summary.txt")
    if ics:
        message.add_attachment(ics, maintype="text", subtype="calendar", filename="vylkor-callback.ics")
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        return {**await send_message(Gateway(client), message), **proof}
