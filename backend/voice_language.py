"""Track the caller’s preferred language across native turns and reconnects."""
import re
import unicodedata

LANGUAGES = {"HINGLISH": "hi", "HINDI": "hi", "TANGLISH": "ta", "TAMIL": "ta", "TELUGU": "te"}
SCRIPTS = {"ta": r"[\u0b80-\u0bff]|\b(?:irukku|aagala|venum|pannala|enna|kulir|illai|unga|enakku)\b",
           "hi": r"[\u0900-\u097f]|\b(?:mera|aap|nahi|nahin|thanda|kya|raha|dijiye)\b",
           "te": r"[\u0c00-\u0c7f]|\b(?:andi|garu|naaku|maaku|ledu|kaadu|kavali|cheyali)\b"}

LANGUAGES.update({"ENGLISH": "en", "KANNADA": "kn", "MALAYALAM": "ml", "MARATHI": "mr",
                  "BENGALI": "bn", "GUJARATI": "gu", "PUNJABI": "pa", "ODIA": "or", "ASSAMESE": "as"})
SCRIPT = {"en": r"[A-Za-z]", "hi": r"[\u0900-\u097f]", "mr": r"[\u0900-\u097f]",
          "ta": r"[\u0b80-\u0bff]", "te": r"[\u0c00-\u0c7f]", "kn": r"[\u0c80-\u0cff]",
          "ml": r"[\u0d00-\u0d7f]", "bn": r"[\u0980-\u09ff]", "as": r"[\u0980-\u09ff]",
          "gu": r"[\u0a80-\u0aff]", "pa": r"[\u0a00-\u0a7f]", "or": r"[\u0b00-\u0b7f]"}


# A language request can itself be spoken in the destination or current language.
# Common forms include Telugu "telugulō māṭlāḍaṇḍi" and Hindi "हिंदी में बोलिए".
NATIVE_REQUESTS = {
    "hi": r"हिंदी|हिन्दी|இந்தி|హిందీ|hind[iī]",
    "ta": r"தமிழ்|தமிழில|तमिल|తమిళ|tami[lḻ]",
    "te": r"తెలుగు|తెలుగులో|तेलुगु|தெலுங்கு|telugu",
    "kn": r"ಕನ್ನಡ|कन्नड़|kannada",
    "ml": r"മലയാള|मलयालम|malayalam",
    "en": r"अंग्रेज़ी|अंग्रेजी|ఆంగ్లం|ఆంగ్లము|ஆங்கில|இங்கிலீஷ்|ఇంగ్లీష్|english",
    "mr": r"मराठी|marathi", "bn": r"বাংলা|बंगाली|bengali",
    "gu": r"ગુજરાતી|गुजराती|gujarati", "pa": r"ਪੰਜਾਬੀ|पंजाबी|punjabi",
    "or": r"ଓଡ଼ିଆ|odia", "as": r"অসমীয়া|assamese",
}
REQUEST_VERB = re.compile(
    r"speak|switch|continue|use |talk|respond|बोल|बात|बताइ|చెప్ప|మాట్లాడ|பேச|சொல்ல|மாற்ற|"
    r"മാറ്റ|സംസാരി|പറയ|ಮಾತನಾಡ|ಹೇಳ|bolo|boliye|bolna|pesunga|pesu|matlad|chepp|maatlad", re.I)


def language(dialect: str, text: str, previous: str | None = None) -> str:
    current = previous or LANGUAGES.get(dialect.upper())
    if REQUEST_VERB.search(text):
        for code, names in NATIVE_REQUESTS.items():
            if re.search(names, text, re.I):
                return code
    if current:
        # A complete turn in a new native script is itself a language switch.
        letters = [ch for ch in text if ch.isalpha()]
        for code in ("te", "ta", "kn", "hi"):
            if code == current or code == "hi" and current == "mr":
                continue
            count = sum(bool(re.fullmatch(SCRIPT[code], ch)) for ch in letters)
            if count >= 4 and count >= len(letters) * .72:
                return code
        return current
    for code in ("kn", "ml", "gu", "pa", "or", "bn", "ta", "te", "hi"):
        if re.search(SCRIPTS.get(code, SCRIPT[code]), text, re.I):
            return code
    return "en"


STRICT_NAMES = {"te": "Telugu", "hi": "Hindi", "ta": "Tamil", "kn": "Kannada"}
FOREIGN_JARGON = re.compile(
    r"priority follow.up alert accepted|escalation accepted|ప్రాధాన్యత\s*అనుసరణ\s*హెచ్చరిక|"
    r"अनुवर्ती अलर्ट स्वीकार|பின்தொடர்தல் எச்சரிக்கை|ಅನುಸರಣಾ ಎಚ್ಚರಿಕೆ", re.I)
IDENTIFIERS = re.compile(r"(?<![A-Za-z])(?:[A-Z]{1,8}-[A-Z0-9-]+|AC|TV|LED|GPS|IST|AM|PM|Vylkor(?: Desk)?|Google|Gmail)(?![A-Za-z])", re.I)
UNFINISHED = re.compile(
    r"^(?:(?:uh|um|erm|hmm|ah|well|actually|okay)[,. ]*)*"
    r"(?:can you help (?:me )?to|could you (?:help (?:me )?to)?|can you|i (?:would like|want|need) to|"
    r"wait(?: (?:a moment|a second|please))?|(?:please )?let me (?:finish|speak)(?: (?:first|please|speaking))?)?$", re.I)


def wants_floor(text: str) -> bool:
    value = text.strip().strip(".…?! ,").strip()
    return bool(value and UNFINISHED.fullmatch(value))


def foreign_scripts(text: str, lang: str) -> list[str]:
    """Diagnostic script classes only. A single unexpected letter can identify an account or reference."""
    if lang not in STRICT_NAMES:
        return []
    classes = set()
    for ch in IDENTIFIERS.sub("", text):
        if (ch.isalpha() or unicodedata.category(ch).startswith("M")) and not re.fullmatch(SCRIPT[lang], ch):
            if ch.isascii():
                classes.add("LATIN")
            else:
                family = unicodedata.name(ch, "OTHER").split()[0]
                classes.add(family if family in {"LATIN", "GREEK", "CYRILLIC", "ARABIC", "MALAYALAM", "GUJARATI",
                            "DEVANAGARI", "TELUGU", "TAMIL", "KANNADA", "BENGALI", "GURMUKHI", "ORIYA"} else "OTHER")
    return sorted(classes)


def script_issue(text: str, lang: str) -> str:
    if FOREIGN_JARGON.search(text):
        return "internal_phrase"
    if lang not in STRICT_NAMES:
        return ""
    value = IDENTIFIERS.sub("", text)
    own_script = False
    for ch in value:
        if not (ch.isalpha() or unicodedata.category(ch).startswith("M")):
            continue
        if not re.fullmatch(SCRIPT[lang], ch):
            return "foreign_script"
        own_script = True
    if not own_script and not (text.strip() and IDENTIFIERS.search(text)):
        return "missing_transcript"
    return ""
