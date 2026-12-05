"""Synthetic provider artifacts returned to the session audit store."""
from datetime import timedelta

from .common import ToolError, fingerprint, slides_from_metrics, slot_time
from .grounding import local_search
from .schema import JSON

SENSORS: dict[str, tuple[JSON, JSON]] = {
    "AC": ({"compressor": "cycling", "roomCelsius": 29.4, "targetCelsius": 24, "fault": "TEMP_SYNC"},
           {"compressor": "running", "roomCelsius": 29.4, "targetCelsius": 24, "fault": None}),
    "refrigerator": ({"door": "closed", "compartmentCelsius": 8, "fault": "CONTROL_SYNC"},
                     {"door": "closed", "compartmentCelsius": 8, "fault": None}),
    "washing machine": ({"doorLock": "engaged", "cycle": "paused", "fault": "CONTROL_SYNC"},
                        {"doorLock": "engaged", "cycle": "ready", "fault": None}),
}


def run_fixture(name: str, args: JSON, session_id: str, *, reset: bool = False) -> JSON:
    tag = fingerprint(session_id, name, args)[:12]
    ticket = f"ZD-{100000 + int(fingerprint(session_id, 'ticket')[:9], 16) % 9000000}"
    appliance = args.get("appliance", "AC")
    if "ticketId" in args and args["ticketId"] != ticket:
        raise ToolError("The sandbox ticket ID does not belong to this session.")
    if name in ("get_warranty", "search_sop"):
        return local_search(appliance, "warranty" if name == "get_warranty" else "sop", args.get("query", ""))
    if name in ("check_appliance_sensors", "soft_reset_appliance"):
        initial, final = SENSORS[appliance]
        result: JSON = {"deviceId": "demo-" + appliance.lower().replace(" ", "-"), "appliance": appliance,
                        "sensors": final.copy() if reset or name == "soft_reset_appliance" else initial.copy()}
        if name == "soft_reset_appliance":
            result.update(operationId="reset-" + tag, previous=final.copy() if reset else initial.copy(),
                          resetVerified=True, coolingRecovery="requires observation")
        return result
    if name == "create_ticket":
        return {"ticketId": ticket, "subject": f"{appliance} service request", "issue": args["issue"],
                "customer": args.get("customer", "Demo caller"), "state": "open"}
    if name == "update_ticket":
        return {"ticketId": ticket, "noteId": "note-" + tag, "note": args["note"], "private": True}
    if name == "book_dispatch":
        start = slot_time(args.get("slot"))
        return {"eventId": "evt-" + tag, "ticketId": ticket, "slot": start.isoformat(),
                "end": (start + timedelta(hours=1)).isoformat(), "timeZone": "Asia/Kolkata",
                "calendar": "Sandbox technician dispatch"}
    if name == "append_ledger":
        return {"rowId": "row-" + tag, "row": [args["customer"], appliance, ticket, args["slot"], args.get("cost", 0)],
                "columns": ["Customer", "Appliance", "Ticket", "Visit", "Agreed cost (INR)"]}
    if name == "send_receipt":
        return {"messageId": "email-" + tag, "recipient": args.get("email", "caller@example.invalid"),
                "subject": f"Service visit · {ticket}", "ticketId": ticket, "slot": args["slot"],
                "delivery": "simulated"}
    if name == "create_service_document":
        return {"documentId": "doc-" + tag, "title": f"Service summary · {ticket}", "body": args["summary"]}
    if name == "generate_slides":
        return {"presentationId": "deck-" + tag, **slides_from_metrics(args["metrics"])}
    raise ToolError(f"Unknown sandbox tool: {name}")
