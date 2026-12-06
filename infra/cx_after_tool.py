"""Source uploaded to the CX Agent Studio after-tool callback sandbox."""


def after_tool_callback(tool, input, callback_context, tool_response):
    import json

    tool_names = {}  # Filled from the live CES catalog.
    for raw in ("record_call_turn", "get_phone_handoff", "escalate_to_supervisor", "prepare_phone_transfer"):
        if tool.name in (raw, tool_names.get(raw, raw)):
            # Only these backend tools may supply a handoff receipt to the next model invocation.
            value = {"tool": raw, "event": callback_context.get_variable("vylkor_last_turn", ""), "data": tool_response}
            callback_context.set_variable("vylkor_tool_receipt", json.dumps(value, default=str)[:12000])
            break
    return None
