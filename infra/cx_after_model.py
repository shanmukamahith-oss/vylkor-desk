"""Final-speech callback for the Google telephone channel."""


def after_model_callback(callback_context, llm_response):
    import json
    import re

    locale = callback_context.get_variable("vylkor_voice_locale", "") or "en"
    parts = llm_response.content.parts or []
    bands = {"te": (0xC00, 0xC7F), "ta": (0xB80, 0xBFF), "kn": (0xC80, 0xCFF),
             "ml": (0xD00, 0xD7F), "hi": (0x900, 0x97F), "mr": (0x900, 0x97F)}
    lo, hi = bands.get(locale, (0, 127))
    receipt_id = r"(?i)\b(?:ESC|VYL|TKT|TIC|VD|FIX|CB|SR|REF|VISIT)-[A-Z0-9]{3,24}\b"
    internal = r"\b(?:structuredContent|verifiedAccount|announcePriority|routingStatus|customerAlertAccepted|record_call_turn|caller_consent_required|bookingVerified|workspaceStatus)\b"

    last_input = " ".join(p.text_or_transcript() or "" for p in callback_context.get_last_user_input())
    # The platform may include DTMF as text. Never repeat a verification secret back into audio.
    code_context = re.search(r"keypad|verif|code|otp|कोड|எண்|కోడ్|ಸಂಖ್ಯೆ|കോഡ്", last_input, re.I)
    six_digits = re.fullmatch(r"\s*(?:[0-9][ -]?){6}[#.! ]*", last_input)
    codes = re.findall(r"(?<![0-9])((?:[0-9][ -]?){5}[0-9])(?![0-9])", last_input) if code_context or six_digits else []

    def mixed(text):
        if any(re.sub(r"\D", "", code) in re.sub(r"[^0-9]", "", text) for code in codes):
            return True
        if re.search(internal, text, re.I):
            return True
        body = re.sub(receipt_id, "", text)
        if locale == "en":
            return any(0x900 <= ord(c) <= 0xD7F and c.isalpha() for c in body)
        return any(c.isalpha() and not lo <= ord(c) <= hi for c in body)

    speech = [p.text for p in parts if p.text]
    if not speech or not any(mixed(line) for line in speech):
        return None

    # Use only current-turn verified facts. Do not re-run an action to repair its wording.
    rows = {
        "en": ("How else can I help?", "Your visit is confirmed.", "Your request has high priority.", "Your callback is scheduled.", "Available times:", "Please enter the six-digit code using your keypad.", "Your identity is verified."),
        "hi": ("मैं आपकी और क्या मदद कर सकती हूँ?", "आपकी सेवा यात्रा तय हो गई है।", "आपके अनुरोध को तत्काल प्राथमिकता मिली है।", "आपको वापस कॉल करने का समय तय हो गया है।", "उपलब्ध समय ये हैं।", "कृपया फ़ोन के बटन से छह अंकों का सत्यापन कोड डालें।", "आपकी पहचान की पुष्टि हो गई है।"),
        "te": ("మీకు ఇంకా ఏ సహాయం కావాలి?", "మీ సందర్శన ఖరారైంది.", "మీ అభ్యర్థనకు అత్యవసర ప్రాధాన్యం ఇచ్చాము.", "మీకు తిరిగి కాల్ చేసే సమయం ఖరారైంది.", "అందుబాటులో ఉన్న సమయాలు ఇవి.", "దయచేసి ఆరు అంకెల ధృవీకరణ సంఖ్యను ఫోన్ బటన్లతో నమోదు చేయండి.", "మీ గుర్తింపు నిర్ధారించబడింది."),
        "ta": ("உங்களுக்கு வேறு என்ன உதவி வேண்டும்?", "உங்கள் சேவை வருகை உறுதி செய்யப்பட்டது.", "உங்கள் கோரிக்கைக்கு அவசர முன்னுரிமை வழங்கப்பட்டுள்ளது.", "உங்களை மீண்டும் அழைக்கும் நேரம் உறுதி செய்யப்பட்டது.", "கிடைக்கும் நேரங்கள் இவை.", "தயவுசெய்து ஆறு இலக்கச் சரிபார்ப்பு எண்ணை அழுத்தவும்.", "உங்கள் அடையாளம் உறுதி செய்யப்பட்டது."),
        "kn": ("ನಿಮಗೆ ಇನ್ನೇನು ಸಹಾಯ ಬೇಕು?", "ನಿಮ್ಮ ಸೇವಾ ಭೇಟಿ ಖಚಿತವಾಗಿದೆ.", "ನಿಮ್ಮ ಕೋರಿಕೆಗೆ ತುರ್ತು ಆದ್ಯತೆ ನೀಡಲಾಗಿದೆ.", "ಮರುಕರೆಯ ಸಮಯ ನಿಗದಿಯಾಗಿದೆ.", "ಲಭ್ಯವಿರುವ ಸಮಯಗಳು ಇವು.", "ದಯವಿಟ್ಟು ಆರು ಅಂಕಿಗಳ ಪರಿಶೀಲನಾ ಸಂಖ್ಯೆಯನ್ನು ಫೋನಿನಲ್ಲಿ ಒತ್ತಿ.", "ನಿಮ್ಮ ಗುರುತು ಖಚಿತವಾಗಿದೆ."),
        "ml": ("മറ്റെന്തു സഹായം വേണം?", "നിങ്ങളുടെ സേവന സന്ദർശനം ഉറപ്പായി.", "നിങ്ങളുടെ അഭ്യർഥനയ്ക്ക് അടിയന്തര മുൻഗണന നൽകി.", "തിരികെ വിളിക്കാനുള്ള സമയം ഉറപ്പായി.", "ലഭ്യമായ സമയങ്ങൾ ഇവയാണ്.", "ആറക്ക സ്ഥിരീകരണ സംഖ്യ ഫോണിൽ അമർത്തുക.", "നിങ്ങളുടെ തിരിച്ചറിയൽ ഉറപ്പായി."),
        "mr": ("तुम्हाला आणखी काय मदत हवी आहे?", "तुमची सेवा भेट निश्चित झाली आहे.", "तुमच्या विनंतीला तातडीचे प्राधान्य दिले आहे.", "तुम्हाला परत फोन करण्याची वेळ ठरली आहे.", "उपलब्ध वेळा या आहेत.", "कृपया फोनवरील बटणांनी सहा अंकी पडताळणी क्रमांक दाबा.", "तुमची ओळख पटली आहे."),
    }
    row = rows.get(locale, rows["en"])
    try:
        hint = json.loads(callback_context.get_variable("vylkor_speech_hint", "") or "{}")
    except (ValueError, TypeError):
        hint = {}
    kind = hint.get("kind", "")
    index = {"visit": 1, "urgent": 2, "callback": 3, "slots": 4, "code": 5, "verified": 6}.get(kind, 0)
    # Keep already clean, useful native sentences when there is no business receipt to repeat.
    clean = [sentence.strip() for line in speech for sentence in re.split(r"(?<=[.!?।])\s+", line)
             if sentence.strip() and not mixed(sentence) and any(c.isalpha() for c in sentence)]
    safe = " ".join(clean) if index == 0 and clean else row[index]
    if kind in ("visit", "callback", "slots", "urgent"):
        detail = str(hint.get("detail", ""))
        if re.fullmatch(r"[0-9,: ./–-]{1,160}", detail) or (kind == "urgent" and re.fullmatch(receipt_id, detail)):
            safe += " " + detail
    # Preserve function calls and native call controls attached to the same response.
    new_parts = []
    for part in parts:
        if not part.text:
            new_parts.append(part)
        elif safe:
            new_parts.append(Part.from_text(safe))
            safe = ""
    return LlmResponse.from_parts(new_parts)
