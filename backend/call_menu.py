"""Customer-originated service selections shared by the web and telephone agents."""
import re
import unicodedata

OPTIONS = {
    "1": "Home Appliances Issue",
    "2": "Track Already Registered Complaint",
    "3": "Book a Technical Visit",
    "4": "Smart Diagnosis & Soft Reset",
    "5": "Request urgent technical specialist follow-up",
    "6": "Request urgent supervisor follow-up",
    "7": "Repeat the Options Menu",
}
SERVICE_PERSONA = (
    "You are Vylkor Desk's appliance service representative. Speak in your own words with a warm, natural voice. "
    "Use one to three short sentences, listen to interruptions, and stay in the caller's chosen language, "
    "including after tool results. Switch only when the caller switches; proper names and ticket references are fine. "
    "Use the signed-in or paired profile for the customer's contact details. A clear request authorizes that action. "
    "When someone reports a broken appliance, acknowledge it and ask what it does. If they mention two appliances, "
    "ask which one to start with. Offer a quick safe check or a technician visit. Let them choose. "
    "Only open a standalone complaint when the caller asks to log one or accepts that specific offer. "
    "Do not claim a case was opened, request a handoff, or close a call just because an appliance was named. "
    "If a caller declines a specialist or supervisor, continue with the service they requested. Frustration and "
    "a failed tool are never consent to contact staff. Only genuine safety hazards or refunds above the threshold "
    "require automatic escalation. Never translate an internal alert, delivery label, or workflow status aloud. "
    "If someone pauses, trails off or asks to finish speaking, keep listening silently. "
    "In Telugu, Hindi, Tamil and Kannada use natural spoken phrasing and the matching script throughout. "
    "Execute a complete callback, visit, lookup or diagnostic request immediately. Ask only for genuinely missing "
    "information. Never invent a booking, spoken consent, delivery, transfer, sensor reading or physical repair. "
    "Describe each verified result once. Scheduled callbacks ring inside the customer portal. The booking email includes a calendar invite and the ready email includes a one-tap join link. Do not promise a cellular ring. "
    "Keep helping after an urgent escalation. Apologize naturally, state the verified case reference and high priority, and explain that the assigned specialist or supervisor will follow up directly by phone or email. Only say a customer or staff email was sent when its own receipt confirms it. Ask if the caller needs further help. Staff messages arrive by email and in ticket history. "
    "Give one safe external troubleshooting step at a time; keep hazardous appliance work for a professional. "
    "Menu: " + "; ".join(key + " " + title for key, title in OPTIONS.items()) + "."
)
TARGETS = {"5": "specialist", "6": "supervisor"}
ALIASES = {
    "1": ("repair", "troubleshoot", "troubleshooting", "repair troubleshoot"),
    "3": ("book technician", "book a technician", "book a visit", "schedule a technician", "technician book karo", "technician visit book pannunga", "technician ni book cheyandi"),
    "2": ("track complaint", "track my complaint", "ticket status", "check ticket status", "complaint status bataiye", "complaint status sollunga", "complaint status cheppandi"),
    "4": ("smart diagnostics", "live smart diagnostics", "soft reset"),
    "5": ("connect with a technical specialist", "talk to specialist", "talk to a specialist", "specialist se baat karni hai", "स्पेशलिस्ट से बात करनी है", "specialist se connect karo", "specialist kitta pesanum", "specialist tho matladali"),
    "7": ("repeat", "repeat menu", "repeat the menu", "hear the options again", "repeat the options", "menu again", "what are my options"),
    "6": ("connect with a supervisor", "supervisor", "escalate", "supervisor se baat karni hai", "सुपरवाइजर से बात करनी है", "supervisor se connect karo", "supervisor kitta pesanum", "supervisor tho matladali"),
}
DIGITS = dict(zip("one two three four five six seven".split(), "1234567"))
# Keep handoff consent anchored to a whole caller utterance in each supported language.
NATIVE_CHOICES = {
    "1": ("एक", "ஒன்று", "ఒకటి", "ಒಂದು", "ഒന്ന്", "उपकरण की समस्या", "சாதனப் பிரச்சினை", "పరికరం సమస్య", "ಗೃಹೋಪಕರಣದ ಸಮಸ್ಯೆ", "ഉപകരണത്തിലെ പ്രശ്നം"),
    "2": ("दो", "இரண்டு", "రెండు", "ಎರಡು", "രണ്ട്", "मेरी शिकायत की स्थिति बताइए", "शिकायत की स्थिति", "புகாரின் நிலை", "నా ఫిర్యాదు స్థితి", "ದೂರಿನ ಸ್ಥಿತಿ", "പരാതിയുടെ സ്ഥിതി"),
    "3": ("तीन", "மூன்று", "మూడు", "ಮೂರು", "മൂന്ന്", "तकनीशियन की विज़िट बुक करें", "तकनीशियन को घर भेजिए", "தொழில்நுட்பர் வருகையைப் பதிவு செய்ய", "నిపుణుడి సందర్శన కావాలి", "ತಂತ್ರಜ್ಞರ ಭೇಟಿಗೆ ಸಮಯ", "സാങ്കേതിക വിദഗ്ധന്റെ സന്ദർശനം"),
    "4": ("चार", "நான்கு", "నాలుగు", "ನಾಲ್ಕು", "നാല്", "उपकरण की जाँच", "சாதனத்தைச் சோதிக்க", "పరికరాన్ని పరీక్షించండి", "ಸಾಧನದ ತಪಾಸಣೆ", "ഉപകരണം പരിശോധിക്കാൻ"),
    "5": ("पाँच", "पांच", "ஐந்து", "ఐదు", "ಐದು", "അഞ്ച്", "तकनीकी विशेषज्ञ से बात कराइए", "मुझे तकनीकी विशेषज्ञ से बात करनी है", "தொழில்நுட்ப நிபுணரிடம் பேச வேண்டும்", "సాంకేతిక నిపుణుడితో మాట్లాడాలి", "ತಜ್ಞರೊಂದಿಗೆ ಮಾತನಾಡಬೇಕು", "വിദഗ്ധനുമായി സംസാരിക്കണം"),
    "6": ("छह", "छः", "ஆறு", "ఆరు", "ಆರು", "ആറ്", "पर्यवेक्षक से बात कराइए", "मुझे पर्यवेक्षक से बात करनी है", "மேற்பார்வையாளரிடம் பேச வேண்டும்", "పర్యవేక్షకుడితో మాట్లాడాలి", "ಮೇಲ್ವಿಚಾರಕರೊಂದಿಗೆ ಮಾತನಾಡಬೇಕು", "മേൽനോട്ടക്കാരനുമായി സംസാരിക്കണം"),
    "7": ("सात", "ஏழு", "ఏడు", "ಏಳು", "ഏഴ്", "विकल्प फिर सुनाइए", "विकल्प दोहराइए", "தேர்வுகளை மீண்டும் சொல்லுங்கள்", "ఎంపికలు మళ్లీ చెప్పండి", "ಆಯ್ಕೆಗಳನ್ನು ಮತ್ತೆ ಹೇಳಿ", "തിരഞ്ഞെടുപ്പുകൾ വീണ്ടും പറയൂ"),
}
OFFER = re.compile(r"still (?:doesn.?t|does not|isn.?t|not|won.?t) work|didn.?t (?:work|help)|already tried|too complicated|not comfortable|(?:want|need|talk to|speak to) (?:to (?:talk|speak) to )?(?:a |an )?(?:human|person)|frustrat|angry|outraged|furious|gussa|unacceptable|fed up|not fixed|not resolved|kaam nahi|work aagala", re.I)


def conference_request(text: str) -> bool:
    return bool(re.search(r"\b(?:conference|three[ -]way|3[ -]way)|\bloop .{0,34}(?:into|in) (?:this|the) call", text, re.I))


def selected_option(text: str, *, offered: bool = False) -> str:
    """Only an affirmative, completed customer utterance can authorize a target."""
    clean = unicodedata.normalize("NFKC", text.strip()).casefold().strip(" ,.!?।")
    clean = re.sub(r"^(?:yes[, ]+|please[, ]+|i(?:'d| would) like (?:to )?|i want to |can you |could you )+", "", clean)
    clean = re.sub(r"[, ]+please$", "", clean)
    digit = re.fullmatch(r"(?:(?:option|press|number|choose|select)\s+)?([1-7]|one|two|three|four|five|six|seven)", clean)
    if digit:
        return DIGITS.get(digit[1], digit[1])
    if len(clean) == 1 and clean.isdecimal() and 1 <= int(clean) <= 7:
        return str(int(clean))
    for option, phrases in ALIASES.items():
        if clean in phrases or clean in NATIVE_CHOICES[option] or clean == OPTIONS[option].casefold():
            return option
    clean = re.sub(r"^(?:(?:ok(?:ay)?|yes|sure)[, ]+)+(?:then |please )?", "", clean)
    # Treat an explicit conference request as a request for that staff member to follow up.
    # A bare mention, hypothetical or refusal must never notify staff.
    if conference_request(clean):
        if re.search(r"\b(?:don['’]?t|do not|never|instead|only if|maybe)\b", clean):
            return ""
        add = re.search(r"(?:^|[.!?] +)(?:please )?(?:loop|add|bring in|include) (?:the |a |your )?"
                        r"(technical specialist|specialist|supervisor|manager)(?: into| in| to| on)? (?:this|the) (?:call|conference)\b", clean)
        if add:
            return "6" if add[1] in {"supervisor", "manager"} else "5"
    contact = re.fullmatch(r"(?:(?:ask|have) (?:a |the |your )?(?:technical )?(specialist|technician|supervisor|manager)"
                           r" (?:to )?(?:call|contact|email|phone) me(?: back)?|(?:add|loop in|bring in) (?:a |the )?"
                           r"(?:technical )?(specialist|technician|supervisor|manager)(?: (?:into|in|to) (?:this|the) (?:call|conference))?)"
                           r"(?: please| urgently| as soon as possible)?", clean)
    if contact:
        return "6" if (contact[1] or contact[2]) in {"supervisor", "manager"} else "5"
    direct = re.fullmatch(r"(?:please )?(?:call|dial|connect me (?:with|to)|put me through to)"
                          r" (?:the |a |your )?(?:live )?(technical specialist|technician|specialist|supervisor|manager)"
                          r"(?: please| now| right away)?", clean)
    if direct:
        return "6" if direct[1] in {"supervisor", "manager"} else "5"
    # A clear contact request may follow the problem description within the same turn.
    requested = re.search(r"(?:^|[.!?;]\s+)(?:(?:i (?:need|want|would like) (?:to )?|can i |could i |please )?"
                          r"(?:speak (?:with|to)|talk (?:with|to)|reach|get me)"
                          r" (?:your |a |the )?(technical specialist|specialist|technician|supervisor|manager)"
                          r"|(?:i (?:need|want)|please ask) (?:a |the |your )?(technical specialist|specialist|technician|supervisor|manager)"
                          r"(?: to)? (?:call|contact|email) me(?: back)?)"
                          r"(?: right now| urgently| as soon as possible| please)?$", clean)
    if requested:
        return "6" if (requested[1] or requested[2]) in {"supervisor", "manager"} else "5"
    target = re.fullmatch(r"(?:(?:talk|speak) to|(?:connect|transfer|forward)(?: my call| me)? to) (?:your |our |a |the )?(technical specialist|technician|specialist|supervisor|manager)(?: now| right away)?", clean)
    if target:
        return "6" if target[1] in {"supervisor", "manager"} else "5"
    if offered:
        if clean in {"technical specialist", "specialist", "the specialist", "technician"}:
            return "5"
        if clean in {"the supervisor", "manager"}:
            return "6"
        if clean in {"continue", "continue with vylkor desk", "stay with you", "no thanks", "neither"}:
            return "continue"
    return ""
