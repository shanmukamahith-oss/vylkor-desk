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
        "en": "One, home appliances issue. Two, track an already registered complaint. Three, book a technical visit. Four, smart diagnosis and soft reset. Five, connect with a technical specialist. Six, connect with a supervisor. Seven, repeat the options menu.",
        "hi": "एक, उपकरण की समस्या। दो, दर्ज शिकायत की स्थिति। तीन, घर पर जाँच का समय लें। चार, उपकरण की जाँच और दोबारा चालू करना। पाँच, तकनीकी विशेषज्ञ से बात करें। छह, पर्यवेक्षक से बात करें। सात, विकल्प फिर सुनें।",
        "ta": "ஒன்று, வீட்டு சாதனப் பிரச்சினை. இரண்டு, புகாரின் நிலை. மூன்று, தொழில்நுட்பர் வருகையைப் பதிவு செய்ய. நான்கு, சாதனத்தைச் சோதித்து மீண்டும் இயக்க. ஐந்து, தொழில்நுட்ப நிபுணரிடம் பேச. ஆறு, மேற்பார்வையாளரிடம் பேச. ஏழு, தேர்வுகளை மீண்டும் கேட்க.",
        "te": "ఒకటి, ఇంటి పరికరం సమస్య. రెండు, ఫిర్యాదు స్థితి తెలుసుకోవడానికి. మూడు, నిపుణుడి సందర్శన కోసం. నాలుగు, పరికరాన్ని పరీక్షించి మళ్లీ ప్రారంభించడానికి. ఐదు, సాంకేతిక నిపుణుడితో మాట్లాడడానికి. ఆరు, పర్యవేక్షకుడితో మాట్లాడడానికి. ఏడు, ఎంపికలు మళ్లీ వినడానికి.",
        "kn": "ಒಂದು, ಗೃಹೋಪಕರಣದ ಸಮಸ್ಯೆ. ಎರಡು, ದೂರಿನ ಸ್ಥಿತಿ. ಮೂರು, ತಂತ್ರಜ್ಞರ ಭೇಟಿಗೆ ಸಮಯ. ನಾಲ್ಕು, ಸಾಧನದ ತಪಾಸಣೆ ಮತ್ತು ಮರುಚಾಲನೆ. ಐದು, ತಜ್ಞರೊಂದಿಗೆ ಮಾತನಾಡಿ. ಆರು, ಮೇಲ್ವಿಚಾರಕರೊಂದಿಗೆ ಮಾತನಾಡಿ. ಏಳು, ಆಯ್ಕೆಗಳನ್ನು ಮತ್ತೆ ಕೇಳಿ.",
        "ml": "ഒന്ന്, വീട്ടുപകരണത്തിലെ പ്രശ്നം. രണ്ട്, പരാതിയുടെ സ്ഥിതി. മൂന്ന്, സാങ്കേതിക വിദഗ്ധന്റെ സന്ദർശനം. നാല്, ഉപകരണം പരിശോധിച്ച് വീണ്ടും പ്രവർത്തിപ്പിക്കാൻ. അഞ്ച്, വിദഗ്ധനുമായി സംസാരിക്കാൻ. ആറ്, മേൽനോട്ടക്കാരനുമായി സംസാരിക്കാൻ. ഏഴ്, തിരഞ്ഞെടുപ്പുകൾ വീണ്ടും കേൾക്കാൻ.",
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
            hidden = ["record_call_turn", "prepare_phone_transfer", "end_phone_call", "end_session"]
            if not recorded:
                hidden += ["create_ticket", "book_technician_visit", "escalate_to_supervisor", "diagnose_or_reset_appliance", "schedule_callback"]
            for name in hidden:
                llm_request.config.hide_tool(tool(name))
        return None

    def phrase(key, english):
        native = {
            "hi": {"retry":"वह बात दर्ज नहीं हो पाई। कृपया फिर बताइए।", "transfer":"अभी बात नहीं जुड़ पाई। आपकी शिकायत खुली है।", "handoff":"पर्यवेक्षक से संपर्क की पुष्टि नहीं हुई। मैं स्थिति देखती हूँ।", "repeat":"कृपया फिर से कहिए।", "bye":"धन्यवाद। आपका दिन अच्छा हो।"},
            "ta": {"retry":"நீங்கள் சொன்னதைப் பதிவு செய்ய முடியவில்லை. மீண்டும் சொல்கிறீர்களா?", "transfer":"இப்போது அழைப்பை இணைக்க முடியவில்லை. உங்கள் புகார் நிலுவையில் உள்ளது.", "handoff":"மேற்பார்வையாளரிடம் சென்றதா என்று பார்த்துச் சொல்கிறேன்.", "repeat":"மீண்டும் சொல்கிறீர்களா?", "bye":"நன்றி. உங்கள் நாள் இனிதாக அமையட்டும்."},
            "te": {"retry":"మీరు చెప్పింది నమోదు కాలేదు. మళ్లీ చెబుతారా?", "transfer":"ఇప్పుడు కాల్ కలవలేదు. మీ ఫిర్యాదు ఇంకా తెరిచే ఉంది.", "handoff":"పర్యవేక్షకుడికి చేరిందో లేదో చూసి చెబుతాను.", "repeat":"దయచేసి మళ్లీ చెబుతారా?", "bye":"ధన్యవాదాలు. మీకు శుభదినం."},
            "kn": {"retry":"ನೀವು ಹೇಳಿದ್ದು ದಾಖಲಾಗಲಿಲ್ಲ. ಮತ್ತೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?", "transfer":"ಈಗ ಕರೆ ಸಂಪರ್ಕವಾಗಲಿಲ್ಲ. ನಿಮ್ಮ ದೂರು ಇನ್ನೂ ತೆರೆದಿದೆ.", "handoff":"ಮೇಲ್ವಿಚಾರಕರಿಗೆ ತಲುಪಿದೆಯೇ ಎಂದು ನೋಡುತ್ತೇನೆ.", "repeat":"ದಯವಿಟ್ಟು ಮತ್ತೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?", "bye":"ಧನ್ಯವಾದಗಳು. ಶುಭ ದಿನ."},
            "ml": {"retry":"പറഞ്ഞത് രേഖപ്പെടുത്താൻ കഴിഞ്ഞില്ല. ഒന്നുകൂടി പറയാമോ?", "transfer":"ഇപ്പോൾ കോൾ ബന്ധിപ്പിക്കാനായില്ല. നിങ്ങളുടെ പരാതി തുറന്നുതന്നെയുണ്ട്.", "handoff":"മേൽനോട്ടക്കാരന് വിവരം ലഭിച്ചോ എന്ന് പരിശോധിക്കാം.", "repeat":"ഒന്നുകൂടി പറയാമോ?", "bye":"നന്ദി. നല്ലൊരു ദിവസം ആശംസിക്കുന്നു."},
        }
        return native.get(locale_code(), {}).get(key, english)

    def unconfirmed():
        return LlmResponse.from_parts([Part.from_text(phrase("retry", "I’m sorry, I couldn’t save that last update. Could you tell me again?"))])

    def verified_handoff(data):
        # MCP clients may preserve structuredContent or wrap the same object as JSON text.
        if isinstance(data, dict):
            if any(key in data for key in ("queue", "verifiedAccount", "supervisorMessage", "callerConnected", "transferStatus")):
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
            if raw == "prepare_phone_transfer":
                return LlmResponse.from_parts([Part.from_text(phrase("transfer", "I couldn’t start the phone connection. Your service case is still open. Would you like to stay on the line with me?"))])
            if raw == "get_phone_handoff" and quiet:
                return LlmResponse.from_parts([])
            if raw == "escalate_to_supervisor":
                return LlmResponse.from_parts([Part.from_text(phrase("handoff", "I’m sorry, I couldn’t confirm the supervisor handoff. Let me check its status with you."))])
            return unconfirmed()
        if raw == "record_call_turn":
            marker = callback_context.get_variable("vylkor_last_turn", "")
            if marker.startswith("pending:"):
                callback_context.set_variable("vylkor_last_turn", marker[8:])
        if raw == "record_call_turn" and str(result.get("selectedOption")) == "7":
            return menu_response()
        if raw == "record_call_turn" and result.get("endRequested") and result.get("farewell"):
            return LlmResponse.from_parts([Part.from_text(phrase("bye", result["farewell"])),
                                           Part.from_function_call(tool("end_phone_call"), {}),
                                           Part.from_end_session(reason="Caller said goodbye")])
        if raw == "record_call_turn" and result.get("prepareTransfer") in ("specialist", "supervisor"):
            return LlmResponse.from_parts([Part.from_function_call(tool("prepare_phone_transfer"), {})])
        if raw == "prepare_phone_transfer":
            message = str(result.get("confirmation") or "I'll keep your service case open.")
            destination = str(result.get("destination") or "")
            if result.get("transferStatus") == "transfer_requested" and re.fullmatch(r"\+[1-9][0-9]{7,14}", destination):
                # GTP reads these runtime variables when the escalated end_session is emitted.
                # Forwarding numbers are not baked into the versioned agent configuration.
                locale = callback_context.get_variable("vylkor_voice_locale", "")
                ref = str(result.get("reference") or "")
                if locale in ("hi", "ta", "te"):
                    words, roles, template = {
                        "hi": ("ज़ीरो एक दो तीन चार पाँच छह सात आठ नौ", ["टेक्निकल स्पेशलिस्ट", "सुपरवाइज़र"],
                               "मैं आपकी कॉल हमारे {} से जोड़ रही हूँ। आपका रेफ़रेंस {} है। अगर कॉल कट जाए, तो उनका सीधा नंबर है प्लस {}।"),
                        "ta": ("பூஜ்ஜியம் ஒன்று இரண்டு மூன்று நாலு ஐந்து ஆறு ஏழு எட்டு ஒன்பது", ["டெக்னிக்கல் ஸ்பெஷலிஸ்ட்", "சூப்பர்வைசர்"],
                               "இப்போ எங்க {} கிட்ட உங்க காலை இணைக்கிறேன். உங்க ரெஃபரன்ஸ் {}. கால் கட் ஆயிட்டா அவங்க நேரடி நம்பர் பிளஸ் {}."),
                        "te": ("సున్నా ఒకటి రెండు మూడు నాలుగు ఐదు ఆరు ఏడు ఎనిమిది తొమ్మిది", ["టెక్నికల్ స్పెషలిస్ట్", "సూపర్‌వైజర్"],
                               "ఇప్పుడు మీ కాల్ మా {} గారికి కలుపుతున్నాను. మీ రిఫరెన్స్ {}. కాల్ కట్ అయితే, వారి డైరెక్ట్ నంబర్ ప్లస్ {}.")
                    }[locale]
                    spoken = " ".join(words.split()[int(d)] for d in destination[1:])
                    message = template.format(roles[0 if result.get("target") == "specialist" else 1], ref, spoken)
                elif locale in ("kn", "ml"):
                    message = {"kn": "ಈಗ ನಿಮ್ಮ ಕರೆಯನ್ನು ಸಂಬಂಧಪಟ್ಟ ತಜ್ಞರಿಗೆ ಸಂಪರ್ಕಿಸುತ್ತಿದ್ದೇನೆ.", "ml": "ഇപ്പോൾ നിങ്ങളുടെ കോൾ ബന്ധപ്പെട്ട വിദഗ്ധന് കൈമാറുന്നു."}[locale]
                transfer = {"phoneNumber": destination}
                callback_context.set_variable("telephonyTransferCall", transfer)
                callback_context.set_variable("escalationMessage", message)
                return LlmResponse.from_parts([Part.from_function_call("end_session", {
                    "reason": "Customer requested a " + str(result.get("target") or "human"),
                    "session_escalated": True,
                    "params": {"telephonyTransferCall": transfer, "escalationMessage": message}
                })])
            return LlmResponse.from_parts([Part.from_text(phrase("transfer", message))])
        if result.get("queue"):
            callback_context.set_variable("vylkor_waiting", True)
            marker = str(result.get("reference") or "") + "|" + str(result["queue"])
            if callback_context.get_variable("vylkor_last_handoff", "") != marker and result.get("confirmation"):
                callback_context.set_variable("vylkor_last_handoff", marker)
                if not result.get("offerHumanChoice") and locale_code() == "en":
                    return LlmResponse.from_parts([Part.from_text(str(result["confirmation"])[:1000])])
        message = result.get("supervisorMessage")
        marker = str(result.get("supervisorMessageId") or message or "")
        if message and callback_context.get_variable("vylkor_last_message", "") != marker:
            callback_context.set_variable("vylkor_last_message", marker)
            return LlmResponse.from_parts([Part.from_text(str(message)[:1200])])
        if raw == "get_phone_handoff" and quiet:
            # A silent poll without a new supervisor reply must stay silent.
            return LlmResponse.from_parts([])
        instruction = llm_request.config.system_instruction if llm_request.config else None
        if raw == "record_call_turn" and instruction and instruction.parts is not None:
            hint = "Answer only in the caller's locked language (" + locale_code() + "). Translate all tool output into that language."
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
            if result.get("requestedSlotIST"):
                hint += " Time requested on this turn: " + str(result["requestedSlotIST"]) + "."
            if result.get("pairing"):
                if result.get("verifiedAccount"):
                    hint += " Pairing is complete. Greet the caller as " + str(result.get("firstName") or "a verified customer") + " and continue with their selected service. Do not request the code again."
                else:
                    hint += " Pairing did not finish: " + str(result.get("pairingMessage") or "Ask them to request a fresh portal code.") + " Never repeat digits."
            if result.get("selectedOption"):
                hint += " The verified customer selected menu option " + str(result["selectedOption"]) + ". Start just that workflow now."
            if result.get("offerHumanChoice"):
                hint += (" Apologize and ask in their language whether they prefer a live technical specialist, a supervisor,"
                         " or to stay with you. Do not redial or claim a connection until they choose.")
            if result.get("queue") and result.get("confirmation"):
                hint += " Actual service receipt: " + str(result["confirmation"])[:550] + "."
            elif result.get("queue"):
                hint += " The handoff has already been announced. Give general help or check status when asked."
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
        for raw in ("record_call_turn", "get_phone_handoff", "escalate_to_supervisor", "prepare_phone_transfer"):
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
            return LlmResponse.from_parts([Part.from_function_call(tool("get_phone_handoff"), {})])
        return continue_with_model()
    if any((part.text or "").strip().startswith("<event>") for part in parts):
        return continue_with_model()

    utterance = " ".join(part.text_or_transcript() or "" for part in parts).strip()
    if not utterance:
        return LlmResponse.from_parts([Part.from_text(phrase("repeat", "Could you repeat that, please?"))])
    reply = " ".join(part.text_or_transcript() or "" for part in callback_context.get_last_agent_output()).strip()
    callback_context.set_variable("vylkor_last_turn", "pending:" + current)
    record = Part.from_function_call(tool("record_call_turn"), {
        "utterance": utterance[:1800], "previous_agent_reply": reply[:800]})
    # Speech and function call share a provider response, so the caller hears the
    # holding cue without waiting for Gmail, Zendesk or Workspace to finish.
    low = utterance.lower().strip(" .?!")
    keypad = re.fullmatch(r"<context>user pressed ([0-9*#]+) on keypad\.</context>", low)
    if keypad:
        low = keypad[1].rstrip("#")
    locale = callback_context.get_variable("vylkor_voice_locale", "")
    if re.search(r"\b(?:in |speak |switch to )(hindi|telugu|tamil|kannada|malayalam|english)\b", low):
        requested = re.search(r"\b(?:in |speak |switch to )(hindi|telugu|tamil|kannada|malayalam|english)\b", low)[1]
        locale = {"hindi":"hi","telugu":"te","tamil":"ta","kannada":"kn","malayalam":"ml","english":"en"}[requested]
    elif re.search(r"[\u0c80-\u0cff]|kannadadalli", low):
        locale = "kn"
    elif re.search(r"[\u0d00-\u0d7f]|malayalathil", low):
        locale = "ml"
    elif re.search(r"[\u0c00-\u0c7f]|naaku|kavali|cheyyandi", low):
        locale = "te"
    elif re.search(r"[\u0b80-\u0bff]|venum|enakku|pannunga|irunga", low):
        locale = "ta"
    elif re.search(r"[\u0900-\u097f]|mujhe|chahiye|kijiye|dijiye|kar do", low):
        locale = "hi"
    elif re.search(r"\b(?:speaking english|in english)\b", low):
        locale = "en"
    if locale:
        callback_context.set_variable("vylkor_voice_locale", locale)
    hint = ""
    if re.fullmatch(r"(?:<dtmf>|dtmf[: ]+)?[23456]#?(?:</dtmf>)?", low) or re.search(
            r"book|diagnos|check.{0,20}(ticket|complaint|status)|track|soft reset|transfer|forward|"
            r"(?:talk|speak) to|supervisor|refund|sparks?|smoke|gas leak|सुपरवाइ|बुक|బుక్|புக்", low):
        if locale == "kn":
            hint = "ಒಂದು ಕ್ಷಣ, ನಿಮ್ಮ ವಿವರಗಳನ್ನು ನೋಡುತ್ತೇನೆ."
        elif locale == "ml":
            hint = "ഒരു നിമിഷം, ഞാൻ പരിശോധിക്കാം."
        elif locale == "te":
            hint = "ఒక్క క్షణం అండి, మీకు సహాయం చేస్తాను."
        elif locale == "ta":
            hint = "ஒரு நிமிஷம் இருங்க, நான் பார்த்துச் சொல்றேன்."
        elif locale == "hi":
            hint = "बस एक सेकंड दीजिए, मैं अभी देखती हूँ।"
        elif low in ("5", "five") or re.search(r"(?:talk|speak|transfer|forward).{0,20}specialist", low):
            hint = "Give me just a second while I get your details ready for our technical specialist."
        elif low in ("6", "six", "supervisor") or re.search(r"(?:talk|speak|transfer|forward).{0,20}supervisor", low):
            hint = "Just a moment while I get your details ready for our supervisor."
        else:
            hint = "Give me just a moment while I check that for you."
    return LlmResponse.from_parts(([Part.from_text(hint)] if hint else []) + [record])
