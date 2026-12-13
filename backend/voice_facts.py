"""Customer facts shared by Gemini Live and the phone agent."""
from datetime import datetime
from zoneinfo import ZoneInfo

from .storage import Doc
from .visit_voice import localize_appointment_times


def error_reason(detail: str) -> str:
    """Stable reason codes for conversation and private-argument-free production logs."""
    lower = detail.casefold()
    for code, phrases in (
        ("caller_consent_required", ("caller would like a complaint", "did not request staff", "customer utterance",
                                     "customer's subsequent agreement", "current caller", "explicit consent", "needs a request from the customer")),
        ("profile_required", ("service profile", "verified profile", "phone and address", "sign in", "verify this caller", "fields in my profile")),
        ("offer_expired", ("expired", "hold ended")),
        ("slot_unavailable", ("no longer available", "slot is unavailable", "slot is occupied", "already reserved", "overlaps another", "outside service hours", "inside service hours")),
        ("calendar_unavailable", ("calendar could not confirm", "calendar availability", "dispatch calendar")),
        ("visit_time_required", ("time expression", "day and time", "future time", "past time", "time zone", "requested clock", "date or time", "which future day", "time must")),
        ("appliance_required", ("appliance category", "which appliance", "supported appliance")),
        ("sensor_unavailable", ("no current sensor", "paired device", "no live device")),
        ("customer_email_unverified", ("customer email needs",)),
        ("workflow_paused", ("paused", "operator has control", "call has ended", "call is complete")),
        ("already_processing", ("already in progress", "reconcile", "different visit", "already has an attempt")),
        ("invalid_arguments", ("tool arguments", "required field", "schema", "unknown customer tool", "validation")),
    ):
        if any(fragment in lower for fragment in phrases):
            return code
    return "operation_unverified"


def voice_facts(result: Doc, language: str = "", observed_at: datetime | None = None) -> Doc:
    if result.get("contactMode") == "priority_follow_up" or result.get("priority") == "urgent" and result.get("reference"):
        target = result.get("target") or ("specialist" if result.get("reason") == "TECHNICAL_SPECIALIST" else "supervisor")
        return {"status": "ok", "reference": result.get("reference"), "target": target,
                "priority": "urgent", "followUpChannels": ["phone", "email"],
                "customerEmailSent": bool(result.get("customerAlertAccepted")),
                "staffEmailSent": bool(result.get("alertAccepted"))}
    keys = ("success", "state", "found", "operation", "sourceMode", "liveReadingAvailable", "sensorReadings",
            "resetVerified", "iotDevice", "deviceChoices", "commandStatus", "commandType", "roundTripMs", "delivery", "scheduledAt", "externalId", "ticketId", "reference", "id", "slot",
            "localDate", "localTime", "localDay", "localWeekday", "emailSent", "emailStatus", "bookingVerified",
            "zendeskTicketId", "zendeskStatus", "appliance", "pending", "date", "requestedPeriod", "holdExpiresAt", "timezone",
            "calendarVerified", "customerEmailSent", "requiredFields", "needs", "requiredField", "nextAction")
    payload = {key: result[key] for key in keys if key in result}
    if status := result.get("status"):
        safe = {"success", "ok", "scheduled", "confirmed", "available", "no_slots", "partial", "pending", "error",
                "needs_input", "not_available", "already_booked", "booking_in_progress", "booking_needs_review", "booked", "review_needed", "unavailable", "held"}
        payload["status"] = status if status in safe else "ok" if result.get("success") else "pending"
    if result.get("error") or result.get("reasonCode"):
        payload["reasonCode"] = result.get("reasonCode") or error_reason(str(result["error"]))
    if result.get("bookingVerified"):
        payload["customerEmailSent"] = bool(result.get("messageId"))
        payload["dispatchEmailSent"] = bool(result.get("dispatchMessageId"))
        if isinstance(result.get("slot"), str):
            try:
                local = datetime.fromisoformat(result["slot"]).astimezone(ZoneInfo("Asia/Kolkata"))
                payload.update(localTime=local.strftime("%I:%M %p IST"), localDate=local.date().isoformat(),
                               timezone="Asia/Kolkata")
            except ValueError:
                pass
    if isinstance(result.get("slots"), list):
        payload["slots"] = [{k: row[k] for k in ("slot", "localTime") if k in row}
                            for row in result["slots"] if isinstance(row, dict)]
    if isinstance(result.get("records"), list):
        fields = ("kind", "reference", "ticketId", "status", "state", "slot", "queue", "appliance",
                  "assignedSpecialist", "zendeskTicketId")
        payload["records"] = [{k: row[k] for k in fields if k in row}
                              for row in result["records"][:5] if isinstance(row, dict)]
    if isinstance(result.get("sources"), list):
        payload["sources"] = [{k: row[k] for k in ("title", "excerpt") if k in row}
                              for row in result["sources"][:3] if isinstance(row, dict)]
    if result.get("name") in {"get_warranty", "search_sop"} and result.get("answer"):
        payload["answer"] = result["answer"]
    if language and observed_at:
        localize_appointment_times(payload, language, observed_at)
    return payload
