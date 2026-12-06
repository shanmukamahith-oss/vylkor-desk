"""Conservative text entry for verified actions using the same tools as voice."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import re

from vylkor_mcp.common import IST, slot_time

from .storage import Doc

APPLIANCES = {"air conditioner": "AC", "a/c": "AC", "ac": "AC", "fridge": "refrigerator",
              "refrigerator": "refrigerator", "washer": "washing machine", "washing machine": "washing machine"}
VISIT = re.compile(r"\b(?:book|reserve|schedule|arrange)\b.{0,36}\b(?:visit|appointment|service|dispatch|technician|engineer)|"
                   r"\b(?:send|bhejo|anuppunga|need)\b.{0,28}\b(?:technician|engineer)|"
                   r"\b(?:technician|engineer)\b.{0,32}\b(?:bhej\w*|anupp\w*|venum|chahiye|visit|tomorrow|at)\b", re.I)
CANCEL = re.compile(r"\b(?:don't|do not|cancel|never mind|nevermind|no need|mat bhej\w*)\b", re.I)


def appliance_in(history: str) -> str | None:
    hits = re.findall(r"\b(?:" + "|".join(re.escape(a) for a in APPLIANCES) + r")\b", history.casefold())
    return APPLIANCES[hits[-1]] if hits else None


def visit_slot(line: str, today: date | None = None) -> str | None:
    """Require an explicit day and an unambiguous time before a typed dispatch."""
    text = line.casefold()
    explicit = re.search(r"\d{4}-\d\d-\d\dt\d\d:\d\d(?::\d\d)?(?:z|[+-]\d\d:\d\d)", text)
    if explicit:
        try:
            return slot_time(explicit[0].upper()).isoformat()
        except ValueError:
            return None
    date_today = today or datetime.now(IST).date()
    if re.search(r"day after tomorrow|parso", text):
        day = date_today + timedelta(days=2)
    elif re.search(r"\b(?:tomorrow|kal|naalai|naale|nalai)\b|कल|நாளை", text):
        day = date_today + timedelta(days=1)
    elif re.search(r"\b(?:today|aaj|indru)\b|आज|இன்று", text):
        day = date_today
    elif value := re.search(r"\b\d{4}-\d\d-\d\d\b", text):
        try:
            day = date.fromisoformat(value[0])
        except ValueError:
            return None
    else:
        return None
    clocks = list(re.finditer(r"(?<![\d:-])\b(\d{1,2})(?::(\d\d))?\s*(a\.?m\.?|p\.?m\.?|baje|mani)?(?![\d:-])", text))
    for clock in reversed(clocks):
        hour, minute, mark = int(clock[1]), int(clock[2] or 0), (clock[3] or "").replace(".", "")
        if not mark or mark in {"baje", "mani"}:
            if re.search(r"morning|subah|kaalai|सुबह|காலை", text):
                mark = "am"
            elif re.search(r"evening|shaam|afternoon|maalai|शाम|மாலை", text):
                mark = "pm"
            elif not clock[2] or 1 <= hour <= 12:
                continue
        if mark in {"am", "pm"}:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if mark == "pm" else 0)
        if hour <= 23 and minute <= 59:
            return datetime.combine(day, time(hour, minute), IST).isoformat()
    return None


def intent(doc: Doc, text: str) -> tuple[str | None, Doc, str, str]:
    """Return tool, arguments, clarification, and missing booking context."""
    history = " ".join(t["text"] for t in doc["transcript"][-12:] if t["speaker"] == "caller")
    appliance = appliance_in(history)
    current = text.casefold()
    pending = doc.get("_pendingVisit", "")
    if CANCEL.search(text):
        return None, {}, "I have stopped the pending request. Previously verified actions are recorded in the console.", ""
    if VISIT.search(text) or pending:
        combined = (pending + " " + text).strip()[-640:]
        slot = visit_slot(combined)
        if not appliance:
            return None, {}, "Which appliance needs a technician?", combined
        if not slot:
            return None, {}, "What day and time should I book? Please include AM or PM, India time.", combined
        return "book_service_visit", {"appliance": appliance, "slot": slot}, "", ""
    if re.search(r"(slides|weekly|operations deck)", current):
        return "generate_slides", {}, "", ""
    if not appliance:
        return None, {}, "Which appliance needs service — AC, refrigerator, or washing machine?", ""
    if re.search(r"\breset\b", current):
        if re.search(r"\b(?:how|can|should|why)\b", current) and not re.search(r"(?:please reset|can you reset)", current):
            return None, {}, "I can request a soft reset of the enrolled device state. Say “reset my appliance” to proceed.", ""
        return "soft_reset_appliance", {"appliance": appliance}, "", ""
    if re.search(r"sensor|diagnos|telemetry|device state", current):
        return "check_appliance_sensors", {"appliance": appliance}, "", ""
    if re.search(r"(?:open|create|raise|file).{0,20}ticket", current):
        return "create_ticket", {"appliance": appliance, "issue": text[:500]}, "", ""
    name = "get_warranty" if re.search(r"warranty|guarantee|coverage", current) else "search_sop"
    return name, {"appliance": appliance, "query": text[:400]}, "", ""
