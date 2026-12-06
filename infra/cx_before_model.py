"""Source uploaded to the CX Agent Studio callback sandbox by cx_agent.py."""


def before_model_callback(callback_context, llm_request):
    import json

    tool_names = {}  # Filled from the live CES catalog.

    def tool(name):
        return tool_names.get(name, name)

    def continue_with_model():
        if llm_request.config is not None:
            # Only platform events may record a transcript or close a connected service call.
            for name in ("record_call_turn", "end_phone_call", "end_session"):
                llm_request.config.hide_tool(tool(name))
        return None

    def unconfirmed():
        return LlmResponse.from_parts([Part.from_text("I could not verify the service action. I am still here on the line.")])

    def verified_handoff(data):
        # MCP clients may preserve structuredContent or wrap the same object as JSON text.
        if isinstance(data, dict):
            if any(key in data for key in ("queue", "verifiedAccount", "supervisorMessage", "callerConnected")):
                return data
            for key in ("text_output", "structuredContent", "structured_content", "output", "result", "response", "data", "content", "text"):
                if key in data:
                    value = verified_handoff(data[key])
                    if value:
                        return value
        elif isinstance(data, list):
            for item in data:
                value = verified_handoff(item)
                if value:
                    return value
        elif isinstance(data, str) and data.lstrip().startswith(("{", "[")):
            try:
                return verified_handoff(json.loads(data))
            except ValueError:
                pass
        return {}

    def deliver(result, raw):
        if not result:
            return unconfirmed()
        if raw == "record_call_turn":
            marker = callback_context.get_variable("vylkor_last_turn", "")
            if marker.startswith("pending:"):
                callback_context.set_variable("vylkor_last_turn", marker[8:])
        if result.get("queue") or result.get("status") == "supervisor":
            callback_context.set_variable("vylkor_waiting", True)
            message = result.get("supervisorMessage")
            marker = str(result.get("supervisorMessageId") or message or "")
            if message and callback_context.get_variable("vylkor_last_message", "") != marker:
                callback_context.set_variable("vylkor_last_message", marker)
                return LlmResponse.from_parts([Part.from_text(str(message)[:1200])])
            if result.get("queue") and result.get("confirmation"):
                return LlmResponse.from_parts([Part.from_text(str(result["confirmation"])[:1500])])
            return unconfirmed()
        return continue_with_model()

    events = [event for event in callback_context.events if event.is_user()
              and any(part.text_or_transcript() for part in event.parts())]
    current = events[-1].id if events else callback_context.invocation_id
    saved = callback_context.get_variable("vylkor_tool_receipt", "")
    if saved:
        callback_context.remove_variable("vylkor_tool_receipt")
        try:
            saved = json.loads(saved)
            if saved["event"].removeprefix("pending:") == current:
                return deliver(verified_handoff(saved["data"]), saved["tool"])
        except (TypeError, ValueError, KeyError):
            return unconfirmed()

    # Some CES runtime versions include tool responses in the LLM request as well.
    last_parts = (llm_request.contents[-1].parts or []) if llm_request.contents else []
    for part in last_parts:
        if part.function_response is None:
            continue
        for raw in ("record_call_turn", "get_phone_handoff", "escalate_to_supervisor"):
            if part.function_response.name in (raw, tool(raw)):
                return deliver(verified_handoff(part.function_response.response), raw)
        if callback_context.get_variable("vylkor_last_turn", "").startswith("pending:"):
            return unconfirmed()
        return continue_with_model()

    last = callback_context.get_variable("vylkor_last_turn", "")
    if last == "pending:" + current:
        return unconfirmed()
    if not current or current == last:
        return continue_with_model()
    callback_context.set_variable("vylkor_last_turn", current)

    parts = callback_context.get_last_user_input()
    if any(part.text == "<event>sys.remote-call-disconnected</event>" for part in parts):
        return LlmResponse.from_parts([Part.from_function_call(tool("end_phone_call"), {}),
                                       Part.from_end_session(reason="Caller disconnected")])
    if any((part.text or "").lstrip().startswith("<") and "no user activity detected" in part.text.lower() for part in parts):
        if callback_context.get_variable("vylkor_waiting", False):
            return LlmResponse.from_parts([Part.from_function_call(tool("get_phone_handoff"), {})])
        return continue_with_model()
    if any((part.text or "").strip().startswith("<event>") for part in parts):
        return continue_with_model()

    utterance = " ".join(part.text_or_transcript() or "" for part in parts).strip()
    if not utterance:
        return LlmResponse.from_parts([Part.from_text("Could you repeat that, please?")])
    reply = " ".join(part.text_or_transcript() or "" for part in callback_context.get_last_agent_output()).strip()
    callback_context.set_variable("vylkor_last_turn", "pending:" + current)
    return LlmResponse.from_parts([Part.from_function_call(tool("record_call_turn"), {
        "utterance": utterance[:1800], "previous_agent_reply": reply[:800]})])
