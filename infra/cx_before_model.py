"""Source uploaded to the CX Agent Studio callback sandbox by cx_agent.py."""


def before_model_callback(callback_context, llm_request):
    import json
    import re

    tool_names = {}  # Filled from the live CES catalog.

    def tool(name):
        return tool_names.get(name, name)

    def locale_code():
        return callback_context.get_variable("vylkor_voice_locale", "") or "en"

    menus = {
        "en": "One, home appliances issue. Two, track an already registered complaint. Three, book a technical visit. Four, smart diagnosis and soft reset. Five, request urgent follow-up from a technical specialist. Six, request urgent follow-up from a supervisor. Seven, repeat the options menu.",
        "hi": "एक, उपकरण की समस्या। दो, दर्ज शिकायत की स्थिति। तीन, घर पर जाँच का समय लें। चार, उपकरण की जाँच और दोबारा चालू करना। पाँच, तकनीकी विशेषज्ञ से तत्काल संपर्क का अनुरोध करें। छह, पर्यवेक्षक से तत्काल संपर्क का अनुरोध करें। सात, विकल्प फिर सुनें।",
        "ta": "ஒன்று, வீட்டு சாதனப் பிரச்சினை. இரண்டு, புகாரின் நிலை. மூன்று, தொழில்நுட்பர் வருகையைப் பதிவு செய்ய. நான்கு, சாதனத்தைச் சோதித்து மீண்டும் இயக்க. ஐந்து, தொழில்நுட்ப நிபுணர் அவசரமாகத் தொடர்புகொள்ளக் கோர. ஆறு, மேற்பார்வையாளர் அவசரமாகத் தொடர்புகொள்ளக் கோர. ஏழு, தேர்வுகளை மீண்டும் கேட்க.",
        "te": "ఒకటి, ఇంటి పరికరం సమస్య. రెండు, ఫిర్యాదు స్థితి తెలుసుకోవడానికి. మూడు, నిపుణుడి సందర్శన కోసం. నాలుగు, పరికరాన్ని పరీక్షించి మళ్లీ ప్రారంభించడానికి. ఐదు, సాంకేతిక నిపుణుడు అత్యవసరంగా సంప్రదించాలని కోరడానికి. ఆరు, పర్యవేక్షకుడు అత్యవసరంగా సంప్రదించాలని కోరడానికి. ఏడు, ఎంపికలు మళ్లీ వినడానికి.",
        "kn": "ಒಂದು, ಗೃಹೋಪಕರಣದ ಸಮಸ್ಯೆ. ಎರಡು, ದೂರಿನ ಸ್ಥಿತಿ. ಮೂರು, ತಂತ್ರಜ್ಞರ ಭೇಟಿಗೆ ಸಮಯ. ನಾಲ್ಕು, ಸಾಧನದ ತಪಾಸಣೆ ಮತ್ತು ಮರುಚಾಲನೆ. ಐದು, ತಾಂತ್ರಿಕ ತಜ್ಞರು ತುರ್ತಾಗಿ ಸಂಪರ್ಕಿಸಲು ಕೋರಲು. ಆರು, ಮೇಲ್ವಿಚಾರಕರು ತುರ್ತಾಗಿ ಸಂಪರ್ಕಿಸಲು ಕೋರಲು. ಏಳು, ಆಯ್ಕೆಗಳನ್ನು ಮತ್ತೆ ಕೇಳಿ.",
        "ml": "ഒന്ന്, വീട്ടുപകരണത്തിലെ പ്രശ്നം. രണ്ട്, പരാതിയുടെ സ്ഥിതി. മൂന്ന്, സാങ്കേതിക വിദഗ്ധന്റെ സന്ദർശനം. നാല്, ഉപകരണം പരിശോധിച്ച് വീണ്ടും പ്രവർത്തിപ്പിക്കാൻ. അഞ്ച്, സാങ്കേതിക വിദഗ്ധൻ അടിയന്തരമായി ബന്ധപ്പെടാൻ അഭ്യർത്ഥിക്കുക. ആറ്, മേൽനോട്ടക്കാരൻ അടിയന്തരമായി ബന്ധപ്പെടാൻ അഭ്യർത്ഥിക്കുക. ഏഴ്, തിരഞ്ഞെടുപ്പുകൾ വീണ്ടും കേൾക്കാൻ.",
    }

    def menu_response(welcome=False):
        menu = menus.get(locale_code(), menus["en"])
        if welcome:
            menu = "Welcome to Vylkor Desk! Say your choice or press a key. " + menu
        return LlmResponse.from_parts([Part.from_customized_response(content=menu, enable_dtmf=True,
                                      disable_barge_in=False, dtmf_endpointing_timeout=1)])

    def continue_with_model(recorded=True):
        if llm_request.config is not None:
            # Only platform events may record a transcript or close a connected service call.
            hidden = ["record_call_turn", "end_phone_call", "end_session"]
            if not recorded:
                hidden += ["get_available_visit_slots", "create_ticket", "book_technician_visit", "escalate_to_supervisor", "diagnose_or_reset_appliance", "schedule_callback"]
            for name in hidden:
                llm_request.config.hide_tool(tool(name))
        return None

    def tell_model(facts, recorded=True):
        instruction = llm_request.config.system_instruction if llm_request.config else None
        if instruction and instruction.parts is not None:
            instruction.parts.append(Part.from_text(facts))
        return continue_with_model(recorded)

    def unconfirmed():
        return tell_model("The previous tool result is unavailable. Do not claim that an action succeeded. "
                          "Identify the missing outcome briefly in the caller's language.", recorded=False)

    def verified_handoff(data):
        # MCP clients may preserve structuredContent or wrap the same object as JSON text.
        if isinstance(data, dict):
            if any(key in data for key in ("queue", "verifiedAccount", "callerConnected")):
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
        if raw == "record_call_turn" and str(result.get("selectedOption")) == "7":
            return menu_response()
        if raw == "record_call_turn" and result.get("endRequested") and result.get("farewell"):
            return LlmResponse.from_parts([Part.from_function_call(tool("end_phone_call"), {}),
                                           Part.from_end_session(reason="Caller said goodbye")])
        if result.get("queue"):
            callback_context.set_variable("vylkor_waiting", True)
        if raw == "get_phone_handoff" and quiet:
            return LlmResponse.from_parts([])
        instruction = llm_request.config.system_instruction if llm_request.config else None
        if raw == "record_call_turn" and instruction and instruction.parts is not None:
            locked = result.get("languageCode")
            if locked in menus:
                callback_context.set_variable("vylkor_voice_locale", locked)
            hint = ("Reply in natural everyday speech in the caller's language (" + locale_code() + "). "
                    "Use the correct script throughout Telugu, Hindi, Tamil and Kannada replies. "
                    "Use service facts to answer the question. Never recite or translate backend status labels.")
            callback = result.get("scheduledCallback")
            if isinstance(callback, dict):
                language = str(callback.get("language", "")).lower()
                code = {"english":"en","hindi":"hi","tamil":"ta","telugu":"te","kannada":"kn","malayalam":"ml"}.get(language, language.split("-")[0])
                if code in menus:
                    callback_context.set_variable("vylkor_voice_locale", code)
                    hint = "Reply only in " + language + "."
                hint += " This is the caller's scheduled callback. Greet them about this issue in their requested language: " + json.dumps(callback, ensure_ascii=False)[:700]

            if result.get("serviceTimeIST"):
                hint += " Current service time in India: " + str(result["serviceTimeIST"]) + "."
            if result.get("callbackReceipt"):
                receipt = result["callbackReceipt"]
                hint += " The callback is booked. Confirm the verified local time once. It rings in the portal with an instant ready email and one-tap join; the booking email contains the Calendar invite. Use the actual email delivery state: " + json.dumps(receipt, ensure_ascii=False)
            if result.get("callbackError"):
                hint += " The callback is unconfirmed. Ask for the missing information in everyday language. Reason code: " + str(result["callbackError"])
            if result.get("requestedSlotIST"):
                hint += " Time requested on this turn: " + str(result["requestedSlotIST"]) + "."
            if result.get("pairing"):
                if result.get("verifiedAccount"):
                    hint += " Pairing is complete. Greet the caller as " + str(result.get("firstName") or "a verified customer") + " and continue with their selected service. Do not request the code again."
                else:
                    hint += " Pairing did not finish. Ask them to request a fresh portal code. Never repeat digits."
            if result.get("selectedOption"):
                hint += " The verified customer selected menu option " + str(result["selectedOption"]) + ". Start just that workflow now."
            if result.get("conferenceUnavailable"):
                hint += " Explain how urgent direct follow-up works and stay on the line to help."
            if result.get("offerHumanChoice"):
                hint += (" Apologize and ask in their language whether they prefer urgent follow-up by a technical specialist, a supervisor,"
                         " or further assistance here. Stay available.")
            if result.get("queue") and (result.get("announcePriority") or raw == "escalate_to_supervisor"):
                facts = {key:result.get(key) for key in ("reference", "queue", "priority", "routing", "zendeskTicketId",
                         "supervisorAlertAccepted", "customerAlertAccepted", "verifiedAccount", "directContactAvailable")}
                hint += (" This service escalation already exists. Respond naturally once in the locked language. "
                         "Apologize briefly. State high priority/urgent and the exact ESC reference; explain that staff "
                         "will follow up directly as soon as possible by phone or email if directContactAvailable is true. "
                         "If contact details are unavailable, offer to pair the caller's portal profile for direct follow-up. Describe each email as sent only "
                         "if its corresponding Accepted flag is true. If the customer is unpaired, offer verification for "
                         "a personal email and give the case reference. Ask what else they need. Keep this call open. "
                         "Verified service facts: " + json.dumps(facts, ensure_ascii=False))
            elif result.get("queue"):
                hint += " The urgent case remains open. Respond to the new question without repeating the previous notice."
            instruction.parts.append(Part.from_text(hint))
        return continue_with_model()

    events = [event for event in callback_context.events if event.is_user()
              and any(part.text_or_transcript() for part in event.parts())]
    current = events[-1].id if events else callback_context.invocation_id
    parts = callback_context.get_last_user_input()
    quiet = any((part.text or "").lstrip().startswith("<") and "no user activity detected" in part.text.lower()
                for part in parts)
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
    last = callback_context.get_variable("vylkor_last_turn", "")
    for part in last_parts:
        if last.removeprefix("pending:") != current or part.function_response is None:
            continue
        for raw in ("record_call_turn", "get_phone_handoff", "escalate_to_supervisor"):
            if part.function_response.name in (raw, tool(raw)):
                return deliver(verified_handoff(part.function_response.response), raw)
        if callback_context.get_variable("vylkor_last_turn", "").startswith("pending:"):
            return unconfirmed()
        return continue_with_model()

    if last == "pending:" + current:
        # A second invocation may precede the after-tool receipt. It is not itself a tool failure.
        return continue_with_model(recorded=False)
    if not current or current == last:
        return continue_with_model()
    callback_context.set_variable("vylkor_last_turn", current)

    if any(part.text == "<event>sys.remote-call-disconnected</event>" for part in parts):
        return LlmResponse.from_parts([Part.from_function_call(tool("end_phone_call"), {}),
                                       Part.from_end_session(reason="Caller disconnected")])
    if any((part.text or "").strip().lower() in ("<event>session start</event>", "<event>welcome</event>",
                                                "<event>sys.welcome</event>") for part in parts):
        if callback_context.get_variable("vylkor_menu_announced", False):
            return LlmResponse.from_parts([])
        callback_context.set_variable("vylkor_menu_announced", True)
        return menu_response(welcome=True)
    if quiet:
        if callback_context.get_variable("vylkor_waiting", False):
            return LlmResponse.from_parts([])
        return continue_with_model()
    if any((part.text or "").strip().startswith("<event>") for part in parts):
        return continue_with_model()

    utterance = " ".join(part.text_or_transcript() or "" for part in parts).strip()
    if not utterance:
        return tell_model("No intelligible speech was received. Ask for clarification briefly in the current language.")
    reply = " ".join(part.text_or_transcript() or "" for part in callback_context.get_last_agent_output()).strip()
    callback_context.set_variable("vylkor_last_turn", "pending:" + current)
    record = Part.from_function_call(tool("record_call_turn"), {
        "utterance": utterance[:1800], "previous_agent_reply": reply[:800]})
    low = utterance.lower().strip(" .?!")
    keypad = re.fullmatch(r"<context>user pressed ([0-9*#]+) on keypad\.</context>", low)
    if keypad:
        low = keypad[1].rstrip("#")
    locale = callback_context.get_variable("vylkor_voice_locale", "")
    if re.search(r"\b(?:in |speak |switch to )(hindi|telugu|tamil|kannada|malayalam|english)\b", low):
        requested = re.search(r"\b(?:in |speak |switch to )(hindi|telugu|tamil|kannada|malayalam|english)\b", low)[1]
        locale = {"hindi":"hi","telugu":"te","tamil":"ta","kannada":"kn","malayalam":"ml","english":"en"}[requested]
    elif not locale and re.search(r"[\u0c80-\u0cff]|kannadadalli", low):
        locale = "kn"
    elif not locale and re.search(r"[\u0d00-\u0d7f]|malayalathil", low):
        locale = "ml"
    elif not locale and re.search(r"[\u0c00-\u0c7f]|naaku|kavali|cheyyandi", low):
        locale = "te"
    elif not locale and re.search(r"[\u0b80-\u0bff]|venum|enakku|pannunga|irunga", low):
        locale = "ta"
    elif not locale and re.search(r"[\u0900-\u097f]|mujhe|chahiye|kijiye|dijiye|kar do", low):
        locale = "hi"
    elif not locale and re.search(r"\b(?:speaking english|in english)\b", low):
        locale = "en"
    if locale:
        callback_context.set_variable("vylkor_voice_locale", locale)
    return LlmResponse.from_parts([record])
