"""Source uploaded to the CX Agent Studio after-tool callback sandbox."""


def after_tool_callback(tool, input, callback_context, tool_response):
    import json
    import re

    tool_names = {}  # Filled from the live CES catalog.
    raw = next((name for name, deployed in tool_names.items() if tool.name in (name, deployed)), tool.name)

    def facts(value):
        if isinstance(value, dict):
            if any(k in value for k in ("status", "verifiedAccount", "queue", "bookingVerified", "availability", "verified", "slots")):
                return value
            for key in ("structuredContent", "structured_content", "text_output", "output", "result", "response", "data", "content", "text"):
                if key in value:
                    nested = facts(value[key])
                    if nested:
                        return nested
        if isinstance(value, list):
            for item in value:
                nested = facts(item)
                if nested:
                    return nested
        if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            try:
                return facts(json.loads(value))
            except ValueError:
                pass
        return {}

    def clock(value):
        # Compact ISO service slots are already in IST. Keep display numeric in every language.
        slot = re.match(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d:\d\d)", str(value))
        return slot[3] + "/" + slot[2] + "/" + slot[1] + " " + slot[4] if slot else ""

    data = facts(tool_response)
    hint = {}
    if data.get("bookingVerified"):
        hint = {"kind": "visit", "detail": clock(data.get("slot", ""))}
    elif data.get("queue") and data.get("reference") and (data.get("announcePriority") or raw == "escalate_to_supervisor"):
        hint = {"kind": "urgent", "detail": data["reference"]}
    elif data.get("callbackReceipt") or (raw == "schedule_callback" and data.get("status") in ("scheduled", "confirmed")):
        hint = {"kind": "callback", "detail": clock((data.get("callbackReceipt") or data).get("slot", ""))}
    elif raw == "get_available_visit_slots" and data.get("slots"):
        times = [clock(slot.get("slot", "")) for slot in data["slots"] if isinstance(slot, dict)]
        if any(times):
            hint = {"kind": "slots", "detail": ", ".join(t for t in times[:5] if t)}
    elif raw in ("lookup_caller_profile", "verify_phone_contact"):
        if data.get("verified"):
            hint = {"kind": "verified"}
        elif data.get("status") in ("enter_code", "code_sent", "verification_sent", "challenge_sent"):
            hint = {"kind": "code"}
    if hint:
        callback_context.set_variable("vylkor_speech_hint", json.dumps(hint))
    if raw in ("record_call_turn", "get_phone_handoff", "escalate_to_supervisor") or (
        raw == "get_available_visit_slots" and isinstance(data.get("slots"), list) and data.get("date")
        or raw == "book_technician_visit" and data.get("bookingVerified")
    ):
        # Never store a raw wrapper, raw tool arguments, contact address or challenge digits.
        keys = ("status", "verifiedAccount", "firstName", "queue", "priority", "routing", "reference",
                "zendeskTicketId", "supervisorAlertAccepted", "customerAlertAccepted", "directContactAvailable",
                "callerConnected", "endRequested", "farewell", "selectedOption", "languageCode", "pairing",
                "scheduledCallback", "callbackReceipt", "callbackError", "serviceTimeIST", "requestedSlotIST",
                "conferenceUnavailable", "offerHumanChoice", "announcePriority", "requestedAvailabilityDate",
                "date", "slots", "holdExpiresAt", "calendarVerified", "bookingVerified", "slot", "reasonCode")
        compact = {k: data[k] for k in keys if k in data}
        value = {"tool": raw, "event": callback_context.get_variable("vylkor_last_turn", ""), "data": compact}
        callback_context.set_variable("vylkor_tool_receipt", json.dumps(value, ensure_ascii=False, default=str))
    return None
