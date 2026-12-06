"""Tool contracts shared by Gemini, the HTTP service, and the MCP transport."""
from typing import Any

JSON = dict[str, Any]


def string(description: str, limit: int = 500) -> JSON:
    return {"type": "string", "description": description, "minLength": 1, "maxLength": limit}


def fields(properties: JSON, *required: str) -> JSON:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def tool(provider: str, label: str, status: str, description: str, parameters: JSON) -> JSON:
    return dict(provider=provider, label=label, status=status, description=description, parameters=parameters)


APPLIANCE = {"type": "string", "enum": ["AC", "refrigerator", "washing machine"]}
TICKET = string("Ticket ID returned by create_ticket for this call.", 80)
CUSTOMER = string("Service recipient display name.", 100)
SLOT = string("Start of the technician visit, ISO 8601 with UTC offset.", 48)
QUERY = string("Appliance symptom, policy question, or troubleshooting query.", 400)
METRICS = fields({
    "calls": {"type": "integer", "minimum": 0},
    "completed": {"type": "integer", "minimum": 0},
    "firstContactFixPct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
    "avgLatencyMs": {"type": ["number", "null"], "minimum": 0},
}, "calls", "completed")

REASONS = ["SAFETY_HAZARD", "HIGH_VALUE_REFUND", "CUSTOMER_ANGER", "MANUAL_REQUEST"]
TOOLS: dict[str, JSON] = {
    "book_service_visit": tool("Google Workspace", "Book complete service visit", "Booked",
        "After obtaining the caller's agreement, book one technician visit with verified calendar, ledger, service document and email receipts. Use this for all appointment requests.",
        fields({"appliance": APPLIANCE, "slot": SLOT}, "appliance")),
    "escalate_to_supervisor": tool("Supervisor routing", "Route warm handoff", "Escalated",
        "Route a live handoff to the appropriate supervisor. Request a callback only if the caller asks for one.",
        fields({"reason": {"type": "string", "enum": REASONS}, "callback": {"type": "boolean"}})),
    "check_appliance_sensors": tool("Google Home", "Read appliance sensors", "Verified",
        "Read the enrolled appliance's diagnostic sensors before discussing a reset.",
        fields({"appliance": APPLIANCE}, "appliance")),
    "soft_reset_appliance": tool("Google Home", "Soft-reset appliance", "Verified",
        "Request an authorized soft reset and read the result. Do not reset when a safety hazard is present.",
        fields({"appliance": APPLIANCE}, "appliance")),
    "create_ticket": tool("Zendesk", "Create support ticket", "Created",
        "Open one support ticket for this session using the caller's reported issue.",
        fields({"appliance": APPLIANCE, "issue": string("Reported fault or service request."), "customer": CUSTOMER}, "appliance", "issue")),
    "update_ticket": tool("Zendesk", "Record escalation note", "Updated",
        "Add a private note to this session's existing support ticket.",
        fields({"ticketId": TICKET, "note": string("Factual internal handoff note.", 1000)}, "ticketId", "note")),
    "book_dispatch": tool("Google Calendar", "Book technician dispatch", "Booked",
        "Reserve a one-hour technician visit for the agreed time. Omit slot only for tomorrow at 10 AM India time.",
        fields({"ticketId": TICKET, "slot": SLOT}, "ticketId")),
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
    "send_receipt": tool("Gmail", "Send booking receipt", "Sent",
        "Send the booking receipt to the operator-configured recipient for this prototype.",
        fields({"ticketId": TICKET, "slot": SLOT, "customer": CUSTOMER, "email": string("Approved recipient address.", 254)}, "ticketId", "slot")),
    "generate_slides": tool("Google Slides", "Generate weekly operations deck", "Automated",
        "Make a weekly operations deck from session metrics supplied by the supervisor service.",
        fields({"metrics": METRICS}, "metrics")),
}
