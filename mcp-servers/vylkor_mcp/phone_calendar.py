"""Calendar attachments for telephone follow-up and resolution without a booked visit."""
from __future__ import annotations

from datetime import UTC, datetime
from email.message import EmailMessage
import re

from .common import fingerprint
from .schema import JSON


def add_case_task(message: EmailMessage, session: str, case: JSON, completed: bool) -> None:
    reference = str(case["reference"])
    if not re.fullmatch(r"[A-Za-z0-9-]{1,48}", reference):
        raise ValueError("Invalid service case reference.")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    event = fingerprint(session, "phone-case-calendar", {"reference":reference})
    summary = ("Resolved service case " if completed else "Priority service follow-up ") + reference
    # A task with no DTSTART/DUE does not book time in the customer's calendar.
    rows = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Vylkor Desk//Service case//EN",
            "CALSCALE:GREGORIAN", "BEGIN:VTODO", f"UID:{event[:32]}@vylkor-desk",
            f"DTSTAMP:{stamp}", f"SUMMARY:{summary}", "CLASS:PRIVATE",
            *(["STATUS:COMPLETED", f"COMPLETED:{stamp}"] if completed else ["STATUS:NEEDS-ACTION", "PRIORITY:1"]),
            "END:VTODO", "END:VCALENDAR"]
    message.add_attachment(("\r\n".join(rows) + "\r\n").encode("ascii"), maintype="text",
                           subtype="calendar", filename=reference + "-case.ics")
