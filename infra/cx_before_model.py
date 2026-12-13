"""Source uploaded to the CX Agent Studio callback sandbox by cx_agent.py."""


def before_model_callback(callback_context, llm_request):
    import json
    import re

    tool_names = {}  # Filled from the live CES catalog.

    def tool(name):
        return tool_names.get(name, name)

    def caller_text(parts):
        # GTP may append its own description of interrupted playback to a genuine speech/DTMF
        # event. It quotes the agent, so it must never become caller intent or caller consent.
        pieces = []
        for part in parts:
            value = part.text_or_transcript() or ""
            value = re.sub(r"<context>agent speaking was interrupted\.(?:(?!</?context>).)*</context>",
                           "", value, flags=re.I | re.S).strip()
            if value:
                pieces.append(value)
        return " ".join(pieces)

    def locale_code():
        return callback_context.get_variable("vylkor_voice_locale", "") or "en"

    menus = {
        "en": "One, appliance help. Two, track a complaint. Three, book a visit. Four, diagnose or reset a device. Five, urgent specialist follow-up. Six, urgent supervisor follow-up. Seven, hear these options again.",
        "hi": "एक, उपकरण की समस्या। दो, दर्ज शिकायत की स्थिति। तीन, घर पर जाँच का समय लें। चार, उपकरण की जाँच और दोबारा चालू करना। पाँच, तकनीकी विशेषज्ञ से तत्काल संपर्क का अनुरोध करें। छह, पर्यवेक्षक से तत्काल संपर्क का अनुरोध करें। सात, विकल्प फिर सुनें।",
        "ta": "ஒன்று, வீட்டு சாதனப் பிரச்சினை. இரண்டு, புகாரின் நிலை. மூன்று, தொழில்நுட்பர் வருகையைப் பதிவு செய்ய. நான்கு, சாதனத்தைச் சோதித்து மீண்டும் இயக்க. ஐந்து, தொழில்நுட்ப நிபுணர் அவசரமாகத் தொடர்புகொள்ளக் கோர. ஆறு, மேற்பார்வையாளர் அவசரமாகத் தொடர்புகொள்ளக் கோர. ஏழு, தேர்வுகளை மீண்டும் கேட்க.",
        "te": "ఒకటి, ఇంటి పరికరం సమస్య. రెండు, ఫిర్యాదు స్థితి తెలుసుకోవడానికి. మూడు, నిపుణుడి సందర్శన కోసం. నాలుగు, పరికరాన్ని పరీక్షించి మళ్లీ ప్రారంభించడానికి. ఐదు, సాంకేతిక నిపుణుడు అత్యవసరంగా సంప్రదించాలని కోరడానికి. ఆరు, పర్యవేక్షకుడు అత్యవసరంగా సంప్రదించాలని కోరడానికి. ఏడు, ఎంపికలు మళ్లీ వినడానికి.",
        "kn": "ಒಂದು, ಗೃಹೋಪಕರಣದ ಸಮಸ್ಯೆ. ಎರಡು, ದೂರಿನ ಸ್ಥಿತಿ. ಮೂರು, ತಂತ್ರಜ್ಞರ ಭೇಟಿಗೆ ಸಮಯ. ನಾಲ್ಕು, ಸಾಧನದ ತಪಾಸಣೆ ಮತ್ತು ಮರುಚಾಲನೆ. ಐದು, ತಾಂತ್ರಿಕ ತಜ್ಞರು ತುರ್ತಾಗಿ ಸಂಪರ್ಕಿಸಲು ಕೋರಲು. ಆರು, ಮೇಲ್ವಿಚಾರಕರು ತುರ್ತಾಗಿ ಸಂಪರ್ಕಿಸಲು ಕೋರಲು. ಏಳು, ಆಯ್ಕೆಗಳನ್ನು ಮತ್ತೆ ಕೇಳಿ.",
        "ml": "ഒന്ന്, വീട്ടുപകരണത്തിലെ പ്രശ്നം. രണ്ട്, പരാതിയുടെ സ്ഥിതി. മൂന്ന്, സാങ്കേതിക വിദഗ്ധന്റെ സന്ദർശനം. നാല്, ഉപകരണം പരിശോധിച്ച് വീണ്ടും പ്രവർത്തിപ്പിക്കാൻ. അഞ്ച്, സാങ്കേതിക വിദഗ്ധൻ അടിയന്തരമായി ബന്ധപ്പെടാൻ അഭ്യർത്ഥിക്കുക. ആറ്, മേൽനോട്ടക്കാരൻ അടിയന്തരമായി ബന്ധപ്പെടാൻ അഭ്യർത്ഥിക്കുക. ഏഴ്, തിരഞ്ഞെടുപ്പുകൾ വീണ്ടും കേൾക്കാൻ.",
    }

    menus["mr"] = "एक, घरगुती उपकरणाची समस्या. दोन, तक्रारीची स्थिती. तीन, तंत्रज्ञाची भेट. चार, उपकरण तपासणी आणि पुन्हा सुरू करणे. पाच, तांत्रिक तज्ज्ञांशी तातडीचा संपर्क. सहा, पर्यवेक्षकाशी तातडीचा संपर्क. सात, पर्याय पुन्हा ऐका."
    # Each phrase is spoken directly by the same configured voice. No model or remote
    # read is needed to ask a static menu question or acknowledge a real service lookup.
    phrases = {
        "en": ("How can I help?", "What is happening with your appliance?", "Which appliance needs a visit, and what day works for you?", "Which appliance would you like me to check?", "Let me check that for you.", "Thank you for calling Vylkor Desk. Goodbye!", "For private service, may I send a code to your saved email, or would you like to give me an email address?"),
        "hi": ("मैं आपकी क्या मदद कर सकती हूँ?", "आपके उपकरण में क्या दिक्कत आ रही है?", "किस उपकरण के लिए और किस दिन तकनीशियन चाहिए?", "आप किस उपकरण की जाँच कराना चाहेंगे?", "एक पल, मैं देखती हूँ।", "कॉल करने के लिए धन्यवाद। आपका दिन शुभ हो!", "पहचान की पुष्टि के लिए क्या आपके दर्ज ईमेल पर कोड भेजूँ, या आप अपना ईमेल बताना चाहेंगे?"),
        "ta": ("உங்களுக்கு என்ன உதவி வேண்டும்?", "உங்கள் சாதனத்தில் என்ன பிரச்சினை?", "எந்தச் சாதனத்திற்கு எந்த நாளில் தொழில்நுட்பர் வர வேண்டும்?", "எந்தச் சாதனத்தைச் சோதிக்க விரும்புகிறீர்கள்?", "ஒரு நிமிடம், பார்க்கிறேன்.", "அழைத்ததற்கு நன்றி. நல்ல நாளாக அமையட்டும்!", "உங்கள் அடையாளத்தை உறுதிசெய்ய, பதிவிலுள்ள மின்னஞ்சலுக்கு எண்ணை அனுப்பலாமா, அல்லது உங்கள் மின்னஞ்சல் முகவரியைச் சொல்கிறீர்களா?"),
        "te": ("మీకు ఎలా సహాయం చేయగలను?", "మీ పరికరంలో ఎలాంటి సమస్య వస్తోంది?", "ఏ పరికరం కోసం, ఏ రోజున నిపుణుడు రావాలి?", "ఏ పరికరాన్ని పరీక్షించాలి?", "ఒక్క క్షణం, పరిశీలిస్తాను.", "ఫోన్ చేసినందుకు ధన్యవాదాలు. మీ రోజు బాగుండాలి!", "మీ గుర్తింపు నిర్ధారణకు నమోదైన ఈమెయిల్‌కు సంఖ్య పంపనా, లేక మీ ఈమెయిల్ చిరునామా చెబుతారా?"),
        "kn": ("ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?", "ನಿಮ್ಮ ಸಾಧನದಲ್ಲಿ ಏನು ತೊಂದರೆಯಾಗಿದೆ?", "ಯಾವ ಸಾಧನಕ್ಕೆ ಯಾವ ದಿನ ತಂತ್ರಜ್ಞರು ಬರಬೇಕು?", "ಯಾವ ಸಾಧನವನ್ನು ಪರಿಶೀಲಿಸಬೇಕು?", "ಒಂದು ಕ್ಷಣ, ಪರಿಶೀಲಿಸುತ್ತೇನೆ.", "ಕರೆ ಮಾಡಿದ್ದಕ್ಕೆ ಧನ್ಯವಾದಗಳು. ಶುಭ ದಿನ!", "ಗುರುತು ಖಚಿತಪಡಿಸಲು ನೋಂದಾಯಿತ ಇಮೇಲಿಗೆ ಸಂಖ್ಯೆ ಕಳುಹಿಸಲೇ ಅಥವಾ ನಿಮ್ಮ ಇಮೇಲ್ ತಿಳಿಸುವಿರಾ?"),
        "ml": ("എന്ത് സഹായം വേണം?", "നിങ്ങളുടെ ഉപകരണത്തിന് എന്താണ് പ്രശ്നം?", "ഏത് ഉപകരണത്തിന് ഏത് ദിവസമാണ് വിദഗ്ധൻ വരേണ്ടത്?", "ഏത് ഉപകരണമാണ് പരിശോധിക്കേണ്ടത്?", "ഒരു നിമിഷം, പരിശോധിക്കാം.", "വിളിച്ചതിന് നന്ദി. നല്ലൊരു ദിവസം ആശംസിക്കുന്നു!", "തിരിച്ചറിയലിന് രജിസ്റ്റർ ചെയ്ത ഇമെയിലിലേക്ക് സംഖ്യ അയയ്ക്കട്ടേ, അതോ നിങ്ങളുടെ ഇമെയിൽ പറയാമോ?"),
        "mr": ("मी कशी मदत करू?", "तुमच्या उपकरणात काय अडचण येते आहे?", "कोणत्या उपकरणासाठी आणि कोणत्या दिवशी तंत्रज्ञ हवेत?", "कोणते उपकरण तपासायचे आहे?", "क्षणभर थांबा, मी तपासते.", "फोन केल्याबद्दल धन्यवाद. शुभ दिवस!", "ओळख पटवण्यासाठी नोंदणीकृत ईमेलवर कोड पाठवू का, की तुम्ही ईमेल पत्ता सांगाल?"),
    }

    def phrase(index):
        return phrases.get(locale_code(), phrases["en"])[index]

    def say(line):
        return LlmResponse.from_parts([Part.from_text(line)])

    def menu_response(welcome=False):
        menu = menus.get(locale_code(), menus["en"])
        if welcome:
            menu = "Welcome to Vylkor Desk. Say your choice or press a key. " + menu
        return LlmResponse.from_parts([Part.from_customized_response(content=menu, enable_dtmf=True,
                                      disable_barge_in=False, dtmf_endpointing_timeout=1)])

    def continue_with_model(recorded=True):
        if llm_request.config is not None:
            # Only platform events may record a transcript or close a connected service call.
            hidden = ["record_call_turn", "get_phone_handoff", "end_phone_call", "end_session"]
            if not recorded:
                hidden += [name for name in tool_names if name not in hidden]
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
            if any(key in data for key in ("queue", "verifiedAccount", "callerConnected", "bookingVerified", "slots", "reasonCode")):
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

    def visit_response(data, booking=False):
        # Dates/times come only from the actual provider receipt. The numeric 24-hour
        # clock and localized connective words avoid switching script mid-sentence.
        labels = {
            "en": ("Open visit times on", "India time", "Which works for you?", "Your visit is booked for", "How else can I help?", "There are no open visits on"),
            "hi": ("उपलब्ध समय", "भारतीय समय", "कौन सा समय ठीक रहेगा?", "आपकी सेवा यात्रा तय हो गई है।", "और क्या मदद करूँ?", "इस दिन कोई समय उपलब्ध नहीं है।"),
            "te": ("అందుబాటులో ఉన్న సమయాలు", "భారత కాలమానం", "మీకు ఏ సమయం అనుకూలం?", "మీ సందర్శన ఖరారైంది.", "ఇంకేమైనా సహాయం కావాలా?", "ఆ రోజున సమయాలు అందుబాటులో లేవు."),
            "ta": ("கிடைக்கும் நேரங்கள்", "இந்திய நேரப்படி", "எந்த நேரம் உங்களுக்கு வசதி?", "உங்கள் சேவை வருகை உறுதியானது.", "வேறு உதவி வேண்டுமா?", "அன்று நேரம் எதுவும் கிடைக்கவில்லை."),
            "kn": ("ಲಭ್ಯವಿರುವ ಸಮಯಗಳು", "ಭಾರತೀಯ ಸಮಯ", "ನಿಮಗೆ ಯಾವ ಸಮಯ ಅನುಕೂಲ?", "ನಿಮ್ಮ ಸೇವಾ ಭೇಟಿ ಖಚಿತವಾಗಿದೆ.", "ಇನ್ನೇನು ಸಹಾಯ ಬೇಕು?", "ಆ ದಿನ ಸಮಯ ಲಭ್ಯವಿಲ್ಲ."),
            "ml": ("ലഭ്യമായ സമയങ്ങൾ", "ഇന്ത്യൻ സമയം", "ഏതു സമയം സൗകര്യമാണ്?", "നിങ്ങളുടെ സന്ദർശനം ഉറപ്പിച്ചു.", "മറ്റെന്തെങ്കിലും സഹായം വേണോ?", "അന്ന് സമയം ലഭ്യമല്ല."),
            "mr": ("उपलब्ध वेळा", "भारतीय वेळ", "कोणती वेळ सोयीची आहे?", "तुमची सेवा भेट निश्चित झाली.", "आणखी काही मदत हवी का?", "त्या दिवशी वेळ उपलब्ध नाही."),
        }
        row = labels.get(locale_code(), labels["en"])
        if booking:
            booked = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)T(\d\d:\d\d)(?::\d\d)?\+05:30", str(data.get("slot", "")))
            if booked and data.get("bookingVerified"):
                day = booked[3] + "/" + booked[2] + "/" + booked[1]
                return say(" ".join([row[3], day, booked[4], row[1] + ".", row[4]]))
        else:
            day = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", str(data.get("date", "")))
            if not day or not isinstance(data.get("slots"), list) or data.get("status") in ("error", "unavailable"):
                return None
            date = day[3] + "/" + day[2] + "/" + day[1]
            times = []
            for slot in data["slots"][:5]:
                match = re.fullmatch(str(data["date"]) + r"T(\d\d:\d\d)(?::\d\d)?\+05:30", str(slot.get("slot", "")))
                if match:
                    times.append(match[1])
            if times:
                return say(" ".join([row[0], date + ".", ", ".join(times), row[1] + ".", row[2]]))
            if not data["slots"] and data.get("reasonCode") == "no_slots_in_requested_period":
                alternatives = {
                    "en": "There are no open times in the period you requested. Would another time of day or date work?",
                    "hi": "आपने जो समय माँगा उसमें कोई जगह खाली नहीं है। दिन का कोई दूसरा समय या तारीख ठीक रहेगी?",
                    "ta": "நீங்கள் கேட்ட நேரத்தில் இடம் இல்லை. வேறு நேரமோ தேதியோ வசதியாக இருக்குமா?",
                    "te": "మీరు అడిగిన సమయంలో ఖాళీ లేదు. వేరే సమయం లేదా తేదీ అనుకూలంగా ఉంటుందా?",
                    "kn": "ನೀವು ಕೇಳಿದ ಸಮಯದಲ್ಲಿ ಖಾಲಿ ಇಲ್ಲ. ಬೇರೆ ಸಮಯ ಅಥವಾ ದಿನ ಅನುಕೂಲವೇ?",
                    "mr": "तुम्ही सांगितलेल्या वेळेत जागा नाही. दुसरी वेळ किंवा तारीख चालेल का?",
                    "ml": "നിങ്ങൾ ചോദിച്ച സമയത്ത് ഒഴിവില്ല. മറ്റൊരു സമയമോ തീയതിയോ സൗകര്യമാണോ?",
                }
                return say(alternatives.get(locale_code(), alternatives["en"]))
            if not data["slots"] and (data.get("calendarVerified") or data.get("holdExpiresAt") or data.get("status") == "no_slots"):
                return say(row[5] + " " + date + ".")
        return None

    def deliver(result, raw):
        if not result:
            return unconfirmed()
        if raw in ("get_available_visit_slots", "book_technician_visit"):
            direct = visit_response(result, raw == "book_technician_visit")
            if direct is not None:
                return direct
        if raw == "record_call_turn":
            callback_context.set_variable("vylkor_admitted", True)
            locked = result.get("languageCode")
            if locked in menus:
                callback_context.set_variable("vylkor_voice_locale", locked)
            marker = callback_context.get_variable("vylkor_last_turn", "")
            if marker.startswith("pending:"):
                callback_context.set_variable("vylkor_last_turn", marker[8:])
        if raw == "record_call_turn" and str(result.get("selectedOption")) == "7":
            return menu_response()
        if raw == "record_call_turn" and result.get("endRequested") and result.get("farewell"):
            # record_call_turn has already persisted end_voice. Speak before the native hang-up.
            callback_context.set_variable("vylkor_closing", True)
            return LlmResponse.from_parts([Part.from_text(phrase(5)), Part.from_end_session(reason="Caller said goodbye")])
        if raw == "record_call_turn" and not result.get("queue") and not result.get("scheduledCallback"):
            requested = str(result.get("requestedAvailabilityDate", ""))
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", requested):
                return LlmResponse.from_parts([Part.from_function_call(tool("get_available_visit_slots"), {"date": requested})])
            option = str(result.get("selectedOption", ""))
            if option == "1":
                return say(phrase(1))
            if option in ("2", "3", "4"):
                if not result.get("verifiedAccount"):
                    return say(phrase(6))
                if option == "2":
                    return LlmResponse.from_parts([Part.from_function_call(tool("get_ticket_status"), {})])
                return say(phrase(2 if option == "3" else 3))
            uttered = caller_text(callback_context.get_last_user_input())
            if social(uttered):
                return say(phrase(0))
        if result.get("queue"):
            callback_context.set_variable("vylkor_waiting", True)
        if raw == "get_phone_handoff" and quiet:
            return LlmResponse.from_parts([])
        instruction = llm_request.config.system_instruction if llm_request.config else None
        if raw == "record_call_turn" and llm_request.config is not None:
            # Minimize the published schema sent to the model after a definitive receipt.
            if result.get("verifiedAccount") is False:
                for private in ("book_technician_visit", "get_ticket_status", "diagnose_or_reset_appliance", "send_appliance_remote_command",
                                "record_first_contact_fix", "schedule_callback", "create_ticket", "get_available_visit_slots"):
                    llm_request.config.hide_tool(tool(private))
            if result.get("announcePriority") or result.get("callbackReceipt"):
                for duplicate in ("escalate_to_supervisor", "schedule_callback"):
                    llm_request.config.hide_tool(tool(duplicate))
        if raw == "record_call_turn" and instruction and instruction.parts is not None:
            hint = ("Reply in natural everyday speech in the caller's language (" + locale_code() + "). "
                    "Use the correct script throughout Telugu, Hindi, Tamil and Kannada replies. "
                    "Use service facts to answer the question. Never recite or translate backend status labels.")
            callback = result.get("scheduledCallback")
            if isinstance(callback, dict):
                language = str(callback.get("language", "")).lower()
                code = {"english":"en","hindi":"hi","tamil":"ta","telugu":"te","kannada":"kn","malayalam":"ml","marathi":"mr"}.get(language, language.split("-")[0])
                if code in menus:
                    callback_context.set_variable("vylkor_voice_locale", code)
                    hint = "Reply only in " + language + "."
                hint += " This is the caller's scheduled callback. Greet them about this issue in their requested language: " + json.dumps(callback, ensure_ascii=False)[:700]

            if result.get("serviceTimeIST"):
                hint += " Current service time in India: " + str(result["serviceTimeIST"]) + "."
            if result.get("callbackReceipt"):
                receipt = result["callbackReceipt"]
                hint += " The callback is booked. Confirm the verified local time once. It rings in the portal with an instant ready email and one-tap join; the booking email contains the Calendar invite. Use the actual email delivery state: " + json.dumps(receipt, ensure_ascii=False)
            if result.get("callbackError") == "portal_account_required":
                hint += " A portal ring requires signing in, saving this phone number and pairing a fresh portal code. Do not confirm a callback."
            elif result.get("callbackError"):
                hint += " The callback is unconfirmed. Ask for the missing information in everyday language. Reason code: " + str(result["callbackError"])
            if result.get("requestedSlotIST"):
                hint += " Time requested on this turn: " + str(result["requestedSlotIST"]) + "."
            if result.get("pairing"):
                if result.get("verifiedAccount"):
                    hint += " Pairing is complete. Greet the caller as " + str(result.get("firstName") or "a verified customer") + " and continue with their selected service. Do not request the code again."
                else:
                    hint += " Pairing did not finish. Ask them to retry with the keypad, or offer a fresh email code. Never repeat digits."
            if result.get("selectedOption"):
                hint += " The caller selected menu option " + str(result["selectedOption"]) + ". Start just that workflow now."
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
                         "If contact details are unavailable, offer to pair a private email verification or the caller’s portal code for direct follow-up. Describe each email as sent only "
                         "if its corresponding Accepted flag is true. If the customer is unpaired, offer verification for "
                         "a personal email and give the case reference. Ask what else they need. Keep this call open. "
                         "Verified service facts: " + json.dumps(facts, ensure_ascii=False))
            elif result.get("queue"):
                hint += " The urgent case remains open. Respond to the new question without repeating the previous notice."
            instruction.parts.append(Part.from_text(hint))
        return continue_with_model()

    def social(text):
        return bool(re.fullmatch(r"(?:hi|hello|hey|can you hear me|are you there|नमस्ते|नमस्कार|வணக்கம்|నమస్కారం|ನಮಸ್ಕಾರ|നമസ്കാരം)[.!?। ]*", text.strip(), re.I))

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
        for raw in ("record_call_turn", "get_phone_handoff", "escalate_to_supervisor", "get_available_visit_slots", "book_technician_visit"):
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
    if callback_context.get_variable("vylkor_speech_hint", ""):
        callback_context.remove_variable("vylkor_speech_hint")

    if callback_context.get_variable("vylkor_closing", False):
        return LlmResponse.from_parts([])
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
        return LlmResponse.from_parts([])
    if any((part.text or "").strip().startswith("<event>") for part in parts):
        return continue_with_model()

    utterance = caller_text(parts)
    if not utterance and any((p.text_or_transcript() or "").lower().startswith("<context>agent speaking was interrupted.") for p in parts):
        return LlmResponse.from_parts([])
    if not utterance:
        return tell_model("No intelligible speech was received. Ask for clarification briefly in the current language.")
    low = utterance.lower().strip(" .?!")
    keypad = re.fullmatch(r"<context>user pressed ([0-9*#]+) on keypad\.</context>", low)
    if keypad:
        low = keypad[1].rstrip("#")
    locale = callback_context.get_variable("vylkor_voice_locale", "")
    named = re.search(r"\b(?:in |speak |switch to )(hindi|telugu|tamil|kannada|malayalam|marathi|english)\b", low)
    if named:
        locale = {"hindi": "hi", "telugu": "te", "tamil": "ta", "kannada": "kn", "malayalam": "ml",
                  "marathi": "mr", "english": "en"}[named[1]]
    else:
        for candidate, pattern in (("te", r"[ఀ-౿]|naaku|kavali|cheyyandi"), ("ta", r"[஀-௿]|venum|enakku|pannunga"),
                                   ("kn", r"[ಀ-೿]|kannadadalli"), ("ml", r"[ഀ-ൿ]|malayalathil"),
                                   ("mr", r"मराठी|मला|आहे|करायचे"), ("hi", r"[ऀ-ॿ]|mujhe|chahiye|kijiye|dijiye")):
            if re.search(pattern, low):
                locale = "mr" if locale == "mr" and candidate == "hi" else candidate
                break
    if locale:
        callback_context.set_variable("vylkor_voice_locale", locale)
    if re.fullmatch(r"(?:um+|uh+|hmm+|erm+|one moment|just a moment|let me think|एक मिनट|ఒక్క నిమిషం|ஒரு நிமிடம்)[.!?…। ]*", low):
        return LlmResponse.from_parts([])
    if callback_context.get_variable("vylkor_admitted", False):
        if social(utterance):
            return say(phrase(0))
        if re.fullmatch(r"(?:7|seven|option seven|repeat (?:the )?(?:menu|options)|ఏడు|ஏழு|सात|ಏಳು|ഏഴ്)", low):
            return menu_response()
    reply = " ".join(p.text_or_transcript() or "" for p in callback_context.get_last_agent_output()).strip()
    callback_context.set_variable("vylkor_last_turn", "pending:" + current)
    record = Part.from_function_call(tool("record_call_turn"), {
        "utterance": utterance[:1800], "previous_agent_reply": reply[:800]})
    # A text part alongside a function call is emitted before waiting for the result.
    # Acknowledgement describes the lookup, never claims an action already succeeded.
    waiting = (low in ("2", "5", "6") or bool(re.search(
        r"\b(?:availab\w*|free (?:times?|slots?)|which (?:times?|slots?)|book(?:ing)?|reserve|confirm (?:that|the|my) (?:time|visit|slot))\b|check (?:my|the) (?:ticket|complaint)|"
        r"(?:connect|speak|talk).{0,35}(?:supervisor|specialist)|schedule.{0,20}call.?back|"
        r"అందుబాటులో|బుక్|பதிவு செய்|கிடைக்கும் நேர|उपलब्ध समय|बुक करो", low)))
    return LlmResponse.from_parts(([Part.from_text(phrase(4))] if waiting else []) + [record])
