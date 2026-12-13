"""Tool contracts shared by Gemini, the HTTP service, and the MCP transport."""
from typing import Any

from .categories import CATEGORIES

JSON = dict[str, Any]


def string(description: str, limit: int = 500) -> JSON:
    return {"type": "string", "description": description, "minLength": 1, "maxLength": limit}


def fields(properties: JSON, *required: str) -> JSON:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def tool(provider: str, label: str, status: str, description: str, parameters: JSON) -> JSON:
    return dict(provider=provider, label=label, status=status, description=description, parameters=parameters)


APPLIANCE = {"type": "string", "enum": list(CATEGORIES)}
TICKET = string("Ticket ID returned by create_ticket for this call.", 80)
CUSTOMER = string("Service recipient display name.", 100)
SLOT = string("Requested India date and time or ISO 8601 timestamp.", 48)
QUERY = string("Appliance symptom, policy question, or troubleshooting query.", 400)
METRICS = fields({
    "calls": {"type": "integer", "minimum": 0},
    "completed": {"type": "integer", "minimum": 0},
    "firstContactFixPct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
    "avgLatencyMs": {"type": ["number", "null"], "minimum": 0},
}, "calls", "completed")

REASONS = ["SAFETY_HAZARD", "HIGH_VALUE_REFUND", "CUSTOMER_ANGER", "MANUAL_REQUEST"]
TOOLS: dict[str, JSON] = {
    "get_available_visit_slots": tool("Google Calendar", "Check available service visits", "Verified",
        "Read the dispatch calendar and hold available one-hour IST visit choices for this customer. Offer only returned times.",
        fields({"date": string("Requested day in India, for example tomorrow or YYYY-MM-DD.", 80)}, "date")),
    "prepare_service_visit": tool("Firestore", "Confirm service profile and time", "Verified",
        "After diagnostic triage, offer the specialist visit for the requested time and read the customer's saved service area and last four phone digits. Wait for explicit agreement before booking.",
        fields({"appliance": APPLIANCE, "slot": SLOT, "issue": string("Reported symptom and triage notes.", 600)}, "appliance", "slot")),
    "book_service_visit": tool("Google Workspace", "Book complete service visit", "Booked",
        "Book directly from the customer's explicit request and stated appointment time. Report confirmed Calendar bookings and distinguish pending paperwork from verified email.",
        fields({"appliance": APPLIANCE, "slot": SLOT, "issue": string("Caller-reported symptom and triage notes.", 600)}, "appliance", "slot")),
    "get_ticket_status": tool("Firestore", "Check ticket or booking", "Verified",
        "Read this signed-in customer's ticket, most recent booking or escalation. Without an ID, look up the latest case.",
        fields({"ticket_id": string("VKT service ticket, ZD Zendesk ticket or escalation reference.", 80), "user_email": string("Must match the signed-in customer.", 254)})),
    "record_first_contact_fix": tool("Firestore", "Record first-contact resolution", "Resolved",
        "Record a safe first-contact resolution only after the caller confirms the reported issue is fixed.",
        fields({"appliance": APPLIANCE, "resolution": string("Confirmed, safe troubleshooting outcome.", 400)}, "appliance", "resolution")),
    "escalate_to_supervisor": tool("Supervisor routing", "Route warm handoff", "Escalated",
        "Route a live handoff to the appropriate supervisor. Request a callback only if the caller asks for one.",
        fields({"reason": {"type": "string", "enum": REASONS}, "callback": {"type": "boolean"}})),
    "diagnose_or_reset_appliance": tool("Connected appliance", "Inspect connected appliance", "Verified",
        "Inspect this caller's named appliance. For multiple units ask which room. Explain measured watts, voltage, coil temperature and fault code in the caller's language. For a paired probe identify its source. A soft reset restarts the collector firmware. Offer it after inspection. Only request it on explicit consent. Report only acknowledged execution. Offer a technician if a fault persists.",
        fields({"appliance": APPLIANCE, "device_id": string("ID of the customer-selected paired device.", 40),
                "operation": {"type": "string", "enum": ["diagnose", "soft_reset"]}}, "appliance", "operation")),
    "send_appliance_remote_command": tool("GCP IoT gateway", "Send selected device command", "Acknowledged",
        "After inspecting the selected device, send only its explicitly confirmed power or IR command and exact setting. "
        "Report execution and measured latency only on EXECUTED acknowledgement. Offer a technician if the fault persists.",
        fields({"appliance": APPLIANCE, "device_id": string("ID of the selected paired device.", 40),
                "operation": {"type": "string", "enum": ["POWER_CYCLE","IR_POWER_TOGGLE","IR_SET_TEMP","IR_SET_MODE","IR_SET_FAN_SPEED"]},
                "temperature_c": {"type":"integer","minimum":16,"maximum":30},
                "mode": {"type":"string","enum":["cool","dry","fan","auto"]},
                "fan_speed": {"type":"string","enum":["low","medium","high","auto"]}}, "appliance","operation")),
    "check_appliance_sensors": tool("Google Home", "Read appliance sensors", "Verified",
        "Read the enrolled appliance's diagnostic sensors before discussing a reset.",
        fields({"appliance": APPLIANCE}, "appliance")),
    "soft_reset_appliance": tool("Google Home", "Soft-reset appliance", "Verified",
        "Request an authorized soft reset and read the result. Do not reset when a safety hazard is present.",
        fields({"appliance": APPLIANCE}, "appliance")),
    "create_ticket": tool("Firestore", "Create support ticket", "Created",
        "Register the customer's complaint with the reported issue. This opens a support ticket and sends confirmation. For a requested appointment use prepare_service_visit.",
        fields({"appliance": APPLIANCE, "issue": string("Reported fault or service request."), "customer": CUSTOMER}, "appliance", "issue")),
    "update_ticket": tool("Firestore", "Record escalation note", "Updated",
        "Add a private note to this session's existing support ticket.",
        fields({"ticketId": TICKET, "note": string("Factual internal handoff note.", 1000)}, "ticketId", "note")),
    "book_dispatch": tool("Google Calendar", "Book technician dispatch", "Booked",
        "Reserve a one-hour technician visit for the agreed time. Omit slot only for tomorrow at 10 AM India time.",
        fields({"ticketId": TICKET, "slot": SLOT}, "ticketId")),
    "publish_visit_reference": tool("Google Calendar", "Publish anonymous visit reference", "Synced",
        "Publish an opaque service reference and appointment time on the dedicated public service calendar after the primary event is confirmed.",
        fields({"ticketId":TICKET, "slot":SLOT}, "ticketId","slot")),
    "get_warranty": tool("Drive & Docs", "Retrieve warranty policy", "Synced",
        "Find cited appliance-specific warranty conditions. Never infer that an individual claim is covered.",
        fields({"appliance": APPLIANCE, "query": QUERY}, "appliance")),
    "search_sop": tool("Drive & Docs", "Retrieve service SOP", "Synced",
        "Retrieve cited appliance-specific frontline troubleshooting procedures.",
        fields({"appliance": APPLIANCE, "query": QUERY}, "appliance")),
    "create_service_document": tool("Drive & Docs", "Generate service document", "Created",
        "Create a service summary document from sources and verified session facts.",
        fields({"ticketId": TICKET, "summary": string("Private service context.", 2500), "appliance": APPLIANCE, "slot": SLOT}, "ticketId", "summary")),
    "append_ledger": tool("Google Sheets", "Append service ledger", "Synced",
        "Append the dispatch record to the configured service ledger. Cost is the agreed amount in INR.",
        fields({"customer": CUSTOMER, "appliance": APPLIANCE, "ticketId": TICKET, "slot": SLOT,
                "cost": {"type": "number", "minimum": 0, "maximum": 100000}}, "customer", "appliance", "ticketId", "slot")),
    "sync_zendesk_booking": tool("Zendesk Support", "Create linked service ticket", "Created",
        "Internal booking step for the verified specialist appointment.",
        fields({"ticketId": TICKET, "slot": SLOT}, "ticketId", "slot")),
    "send_receipt": tool("Gmail", "Send booking receipt", "Sent",
        "Send the verified signed-in customer a service confirmation.",
        fields({"ticketId": TICKET, "slot": SLOT}, "ticketId", "slot")),
    "send_dispatch": tool("Gmail", "Notify technical specialist", "Sent",
        "Send a verified specialist dispatch with the customer contact and service address.",
        fields({"ticketId": TICKET, "slot": SLOT}, "ticketId", "slot")),
    "generate_slides": tool("Google Slides", "Generate weekly operations deck", "Automated",
        "Make a weekly operations deck from session metrics supplied by the supervisor service.",
        fields({"metrics": METRICS}, "metrics")),
}

COMPLAINT_STEPS = {
    "create_complaint_document": ("Drive & Docs", "Create complaint summary"),
    "append_complaint_ledger": ("Google Sheets", "Record complaint in service ledger"),
    "sync_zendesk_complaint": ("Zendesk Support", "Register customer complaint"),
    "send_complaint_receipt": ("Gmail", "Send complaint confirmation"),
}
for step, (provider, label) in COMPLAINT_STEPS.items():
    TOOLS[step] = tool(provider, label, "Verified", "Internal step for a registered customer complaint.",
                       fields({"ticketId": TICKET, "appliance": APPLIANCE, "issue": string("Reported complaint.")},
                              "ticketId", "appliance", "issue"))
