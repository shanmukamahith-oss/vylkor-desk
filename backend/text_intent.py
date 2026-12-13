"""Conservative text entry for verified actions using the same tools as voice."""
from __future__ import annotations

from datetime import datetime, time, timedelta
import re

from vylkor_mcp.common import IST
from vylkor_mcp.appointment_time import CLOCK_WORD, COMPOUND_CLOCK, CLOCK_MINUTES, HOUR_WORDS, dated_text, visit_slot as visit_slot
from vylkor_mcp.categories import CATEGORIES

from .device_intent import telemetry_intent
from .storage import Doc

APPLIANCES = {alias:name for name,(aliases, _, _) in CATEGORIES.items() for alias in (name.casefold(), *aliases)}
APPLIANCES.update({name: "AC" for name in ("एसी", "ए.सी.", "ஏசி", "ஏ.சி.", "ஏ சி", "ఏసీ", "ఏసి", "ఎసి", "ఏ సీ", "ఏసిలు", "ఏసీలో", "ಎಸಿ", "ಎಸಿ ಯಂತ್ರ")})
CONSENT = re.compile(r"^(?:yes|yeah|yep|sure|ok(?:ay)?|confirm(?:ed)?|please (?:book|schedule|proceed)|go ahead|book it|haan|hanji|ji haan|theek hai|aama|seri|ஆம்|சரி|हाँ|हां|ठीक है|(?:అయితే )?సరే|అవును|అలాగే)(?:[.! ,]|$)", re.I)
FIXED = re.compile(r"(?:\b(?:works now|working (?:normally|now|again)|(?:is|it's|that) (?:now )?(?:fixed|resolved)|that fixed it|problem is gone|issue is gone|that worked|it works|ab (?:theek|thik) hai|sari aayiduchu)\b|ठीक हो गया|சரி ஆகிவிட்டது)", re.I)
NEGATIVE = re.compile(r"\b(?:no|not|still|never|don't|do not|but|except|isn't|isn.t|cancel|different|instead|maybe|wait|change|unless|if|nahi|nahin|illai)\b|नहीं|இல்லை", re.I)


def confirmed(text: str) -> bool:
    return bool(CONSENT.search(text.strip()) and not NEGATIVE.search(text))


COMPLAINT_REQUEST = re.compile(
    r"\b(?:open|create|file|raise|log|register|lodge|record|submit|make)\b.{0,38}\b(?:ticket|complaint|case)\b"
    r"|\b(?:ticket|complaint) (?:register|open|file|pannu|karo|kar do)\b"
    r"|शिकायत.{0,18}दर्ज|புகார்.{0,18}பதிவு|(?:ఫిర్యాదు|టికెట్).{0,22}(?:నమోదు|తెరవ|ఓపెన్)"
    r"|(?:ದೂರು|ಟಿಕೆಟ್).{0,20}(?:ದಾಖಲಿ|ನೋಂದಾ|ತೆರೆ)", re.I)
COMPLAINT_DECLINED = re.compile(
    r"\b(?:no need|never|don['’]?t|do not|without|cancel|not to)\b.{0,35}\b(?:open|creat|rais|fil|log|register|lodge|ticket|complaint)"
    r"|వద్దు|చేయొద్దు|नहीं|मत करो|வேண்டாம்|ಬೇಡ", re.I)
COMPLAINT_INFORMATION = re.compile(
    r"\b(?:how|when|why|where|whether|what happens if|tell me (?:about|if)|if I)\b.{0,60}"
    r"\b(?:open|create|raise|file|log|register|lodge|submit|ticket|complaint)\b", re.I)


def complaint_authorized(transcript: list[Doc]) -> bool:
    conversation = [t for t in transcript if t["speaker"] in {"agent", "caller"}]
    index = next((i for i in range(len(conversation) - 1, -1, -1) if conversation[i]["speaker"] == "caller"), -1)
    if index < 0:
        return False
    latest = conversation[index]["text"]
    if COMPLAINT_DECLINED.search(latest) or COMPLAINT_INFORMATION.search(latest):
        return False
    if COMPLAINT_REQUEST.search(latest):
        return True
    prior = conversation[index - 1] if index else {}
    answer = confirmed(latest) or bool(re.fullmatch(r"(?:అవును|సరే|ಹೌದು|ಸರಿ)[.! ]*", latest.strip()))
    return bool(answer and prior.get("speaker") == "agent" and "?" in prior["text"]
                and COMPLAINT_REQUEST.search(prior["text"]) and not COMPLAINT_INFORMATION.search(prior["text"]))


def resolved_text(text: str) -> bool:
    return bool(FIXED.search(text) and not NEGATIVE.search(text) and "?" not in text)

VISIT = re.compile(r"\b(?:book|reserve|schedule|arrange)\b.{0,36}\b(?:visit|appointment|service|dispatch|technician|engineer|specialist)|"
                   r"\b(?:send|bhejo|anuppunga|need)\b.{0,28}\b(?:technician|engineer|specialist)|"
                   r"\b(?:technician|engineer|specialist)\b.{0,32}\b(?:bhej\w*|anupp\w*|venum|chahiye|visit|tomorrow|at)\b", re.I)
# Preserve the caller’s verb in both English and Indic visit requests.
INDIC_VISIT = re.compile(r"भेज दो|भेजना|भेज दीजिए|டெக்னீஷியன்.{0,24}அனுப்ப|டெக்னிஷியன்.{0,24}அனுப்ப|அனுப்புங்க|\bbhej do\b|\banuppung[a-z]*\b", re.I)
CANCEL = re.compile(r"\b(?:cancel|never mind|nevermind|no need (?:for|to)|mat bhej\w*|"
                    r"(?:don't|do not)\s+(?:book|send|schedule|proceed|dispatch))\b", re.I)


VISIT_TOPIC = re.compile(r"\b(?:technician|specialist|on.site|visit|appointment|slots?)\b|స్లాట్|విజిట్|టెక్నీషి|సాంకేతిక నిపుణ", re.I)
BOOK_WORD = re.compile(r"\b(?:book|reserve|schedule)(?: it)?\b|బుక్.{0,16}(?:చే|చె|కావా)|బుకింగ్.{0,12}చే", re.I)
AVAILABLE = re.compile(r"\b(?:availab\w*|free (?:times?|slots?)|(?:times?|slots?).{0,16}free|which (?:times?|slots?))\b|అవైలబుల్|అందుబాటు|ఖాళీ|उपलब्ध|கிடைக்", re.I)
VISIT_REFUSAL = re.compile(r"(?:don['’]?t|do not|never|no need to|stop|cancel)\s+(?:(?:a|the|this|my)\s+)?(?:visit|appointment|book|send|schedule|dispatch)|"
                           r"(?:బుక్|బుకింగ్|విజిట్|స్లాట్).{0,15}(?:వద్దు|చేయకు|చెయ్యకు|చేయకండి|చెయ్యకండి|చేయొద్దు|చెయ్యొద్దు)", re.I)


STAFF_CONTACT = re.compile(r"\b(?:senior|manager|supervisor|escalat\w*)\b|సీనియర్|సూపర్|పర్యవేక్ష", re.I)
CONTACT_REFUSAL = re.compile(r"don['’]?t|do not|no (?:need|call)|never|decline|without|not to|"
                             r"వద్దు|అడగొద్దు|వద్దని|అడగకండి|చేయొద్దు|అవసరం లేదు", re.I)


def booking_clause(text: str) -> str:
    # A caller can decline a senior's phone call and authorize an ordinary visit
    # in the next sentence, in either order. Retain every booking condition.
    if not STAFF_CONTACT.search(text):
        return text
    clauses = re.split(r"(?<=[.!?;।—–])\s*|,\s*(?=(?:please\s+)?(?:just\s+)?(?:book|schedule|reserve)|నాకు)"
                       r"|\s+(?=(?:but|just|instead)\s+(?:please\s+)?(?:book|schedule|reserve))", text, flags=re.I)
    if len(clauses) < 2 or not any(BOOK_WORD.search(part) for part in clauses):
        return text
    kept = [part for part in clauses if not (STAFF_CONTACT.search(part) and CONTACT_REFUSAL.search(part)
                                             and not BOOK_WORD.search(part))]
    return " ".join(part.strip() for part in kept if part.strip())


def held_selection(text: str, offered: Doc, anchor: datetime) -> str | None:
    """Resolve a short answer only against the exact, recently held choices."""
    if not offered.get("slots") or datetime.fromisoformat(offered["holdExpiresAt"]) <= anchor:
        return None
    day = datetime.fromisoformat(offered["date"]).date()
    clean = CLOCK_WORD.sub(lambda hit: str(HOUR_WORDS.index(hit[0]) + 1), text.casefold())
    explicit_day = dated_text(clean, anchor.date())
    if explicit_day and explicit_day[0] != day:
        return None
    clean = explicit_day[1] if explicit_day else clean
    clocks = re.findall(r"(?<![\d:])(\d{1,2})(?::(\d{2}))?(?![\d:])", clean)
    if len(clocks) == 1:
        normalized = visit_slot(day.isoformat() + " " + clean, anchor.date())
        if normalized:
            return normalized if any(x["slot"] == normalized for x in offered["slots"]) else None
        hour, minute = int(clocks[0][0]), int(clocks[0][1] or "0")
        match = [x["slot"] for x in offered["slots"] if (clock := datetime.fromisoformat(x["slot"])).minute == minute
                 and (clock.hour == hour or (1 <= hour <= 12 and (clock.hour % 12 or 12) == hour))]
        return match[0] if len(match) == 1 else None
    return None


def appliance_in(history: str) -> str | None:
    # Live ASR chunks may meet without whitespace ("Deskएसी" or "என்AC").
    # Split script transitions for name matching while preserving the source transcript.
    indic = r"[\u0900-\u0d7f]"
    history = re.sub(rf"(?<=[a-zA-Z])(?={indic})|(?<={indic})(?=[a-zA-Z])", " ", history)
    hits = re.findall(r"(?<!\w)(?:" + "|".join(re.escape(a) for a in sorted(APPLIANCES, key=len, reverse=True)) + r")(?!\w)", history.casefold())
    return APPLIANCES[hits[-1]] if hits else None


STATUS = re.compile(
    r"\b(?:status|track(?:ing)?|update on|what happened to|when is|who is assigned|"
    r"(?:latest|last|recent|existing) (?:service request|ticket|complaint|visit|appointment|booking)|"
    r"(?:ticket|complaint|booking) (?:ka|ki|oda|kya|eppadi)|check (?:my |the )?(?:ticket|complaint|booking))\b"
    r"|(?:स्थिति|நிலை)", re.I
)
REFERENCE = re.compile(r"\b(?:VKT|ESC|VD|ZD)-[a-zA-Z0-9]+\b", re.I)


CALLBACK = re.compile(r"\b(?:call(?:ing)? me(?: back)?|(?:schedule|book|set up|arrange|want|need|request|give me)\b.{0,30}\b(?:a )?call ?back|"
                      r"(?:a )?callback (?:please|at|in|after|tomorrow)|mujhe.{0,25}call|call back kar|enakku.{0,24}call|naaku.{0,24}call)\b"
                      r"|(?:मुझे|मुझको).{0,35}(?:कॉल|फोन)|(?:मिनट|बजे).{0,20}(?:कॉल|फोन)|(?:என்னை|எனக்கு).{0,55}(?:அழை|கால்)"
                      r"|(?:என்னை|எனக்கு).{0,20}பேச|(?:నాకు|నన్ను).{0,55}(?:కాల్|ఫోన్)|(?:ನನಗೆ|എന്നെ).{0,40}(?:ಕರೆ|വിളി)", re.I)
NO_ACTION = re.compile(r"\b(?:do not|don['’]t|never|if|whether|instead of|no need|avoid|stop|cancel|"
                       r"how (?:can|do|would)|what if|do you support|are you able to)\b|मत (?:कर|कीजि)|வேண்டாம்|వద్దు", re.I)


def callback_requested(text: str) -> bool:
    return bool(CALLBACK.search(text) and not NO_ACTION.search(text))


def requested_callback_slot(text: str, observed_at: datetime) -> datetime | None:
    """Interpret relative time against the actual caller turn, including midnight."""
    anchor = observed_at.astimezone(IST)
    clean = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", text.casefold())
    clean = COMPOUND_CLOCK.sub(lambda m: f"{HOUR_WORDS.index(m[1])+1}:{CLOCK_MINUTES[m[2]]:02d}", clean)
    clean = CLOCK_WORD.sub(lambda m: str(HOUR_WORDS.index(m[0])+1), clean)
    numbers = {"एक":"1", "दो":"2", "तीन":"3", "पाँच":"5", "दस":"10", "இரண்டு":"2", "ஐந்து":"5",
               "రెండు":"2", "ఐదు":"5", "ಎರಡು":"2", "രണ്ട്":"2", "do":"2", "paanch":"5", "rendu":"2"}
    for word, digit in numbers.items():
        clean = re.sub(r"(?<!\w)" + word + r"(?!\w)", digit, clean)
    regional = re.search(r"(\d{1,3})\s*(मिनट|घंट[ेा]|நிமிட|மணி|నిమిష|గంట|ನಿಮಿಷ|മിനിറ്റ്|minute|minat|nimish)\S*\s*(?:के )?(?:बाद|में|பிறகு|கழித்து|తర్వాత|తరువాత|ನಂತರ|ശേഷം|baad|mein|lo)", clean)
    if regional:
        hours = regional[2].startswith(("घंट", "மணி", "గంట"))
        return anchor.replace(microsecond=0) + timedelta(minutes=int(regional[1]) * (60 if hours else 1))
    relative = re.search(r"\b(?:in|after)\s+(\d{1,3})\s*(minutes?|mins?|hours?|hrs?)\b", clean)
    if relative:
        n = int(relative[1])
        return anchor.replace(microsecond=0) + timedelta(minutes=n * (60 if relative[2].startswith("h") else 1))
    if slot := visit_slot(text, anchor.date()):
        return datetime.fromisoformat(slot)
    if re.search(r"\b(?:either|between|or)\b", clean):
        return None
    clocks = list(re.finditer(r"(?<![\d:-])(\d{1,2})(?::([0-5]\d)\s*(a\.?m\.?|p\.?m\.?)?|\s*(a\.?m\.?|p\.?m\.?))(?![\d:-])", clean))
    if not clocks:
        return None
    # Speech often repeats the same time, adding AM/PM in the second phrase.
    explicit = [clock for clock in clocks if clock[3] or clock[4]]
    match = (explicit or clocks)[-1]
    hour, minute = int(match[1]), int(match[2] or "0")
    mark = (match[3] or match[4] or "").replace(".", "")
    if not mark and 1 <= hour <= 12:
        if re.search(r"\b(?:tonight|at night|evening|afternoon|shaam|raat)\b|शाम|रात|மாலை|இரவு|సాయంత్రం|రాత్రి", clean):
            mark = "am" if hour == 12 and re.search(r"night|raat|रात|இரவு|రాత్రి", clean) else "pm"
        elif re.search(r"\b(?:morning|subah|kaalai)\b|सुबह|காலை|ఉదయం", clean):
            mark = "am"
    if hour > 23 or (mark and not 1 <= hour <= 12):
        return None
    if mark:
        hours = [hour % 12 + (12 if mark == "pm" else 0)]
    elif 1 <= hour <= 12:
        hours = [hour % 12, hour % 12 + 12]
    else:
        hours = [hour]
    try:
        dated = dated_text(clean, anchor.date())
    except ValueError:
        return None
    day = dated[0] if dated else anchor.date()
    if not dated and re.search(r"\btonight\b", clean):
        dated = (day, clean)
    dates = [day] if dated else [day, day + timedelta(days=1)]
    candidates = sorted(datetime.combine(d, time(h, minute), IST) for d in dates for h in hours)
    return next((dt for dt in candidates if dt > anchor), candidates[0] if dated else None)


def intent(doc: Doc, text: str) -> tuple[str | None, Doc, str, str]:
    """Return tool, arguments, clarification, and missing booking context."""
    history = " ".join(t["text"] for t in doc["transcript"][-12:] if t["speaker"] == "caller")
    appliance = appliance_in(history)
    current = text.casefold()
    pending = doc.get("_pendingVisit", "")
    offer = doc.get("_visitOffer") or {}
    if CANCEL.search(booking_clause(text)):
        return None, {}, "I have stopped this request. You can check an existing ticket in My Tickets & Bookings.", ""
    if AVAILABLE.search(text) and not BOOK_WORD.search(booking_clause(text)):
        selected_day = dated_text(current, datetime.now(IST).date())
        return "get_available_visit_slots", {"date":selected_day[0].isoformat() if selected_day else "requested day"}, "", ""
    if doc.get("_availableVisits") and appliance and not VISIT_REFUSAL.search(text):
        choice = visit_slot(booking_clause(text)) or held_selection(text, doc["_availableVisits"], datetime.now(IST))
        if choice:
            return "book_service_visit", {"appliance":appliance, "slot":choice}, "", ""
    if offer and confirmed(text):
        return "book_service_visit", offer["arguments"], "", ""
    reference = REFERENCE.search(text)
    changing = re.search(r"\b(?:change|move|reschedule|postpone)\b", current) and re.search(r"visit|appointment|booking|ticket", current)
    if changing:
        return None, {}, "A supervisor can help change an existing visit. Would you like me to connect you?", ""
    if not (VISIT.search(text) or INDIC_VISIT.search(text)) and (reference or STATUS.search(text) or re.fullmatch(r"my (?:ticket|booking|appointment)[.?!]?", current.strip())):
        return "get_ticket_status", ({"ticket_id":reference[0].upper()} if reference else {}), "", ""
    if appliance and resolved_text(text):
        return "record_first_contact_fix", {"appliance":appliance, "resolution":text[:400]}, "", ""
    if VISIT.search(text) or INDIC_VISIT.search(text) or pending:
        combined = (pending + " " + text).strip()[-640:]
        slot = visit_slot(combined)
        if not appliance:
            return None, {}, "Which appliance needs a specialist?", combined
        if not slot:
            return None, {}, "Which day and time work for you? Please include AM or PM, India time.", combined
        if len([t for t in doc["transcript"] if t["speaker"] == "caller"]) < 2:
            return None, {}, CATEGORIES[appliance][1], combined
        return "prepare_service_visit", {"appliance":appliance, "slot":slot, "issue":history[:500]}, "", ""
    if re.search(r"(slides|weekly|operations deck)", current):
        return "generate_slides", {}, "", ""
    if not appliance:
        name = (doc.get("customerProfile") or {}).get("name", "").split()
        greeting = f"Hello {name[0]}." if name else "Hello."
        return None, {}, greeting + " Which appliance needs attention?", ""
    if complaint_authorized(doc["transcript"]):
        return "create_ticket", {"appliance": appliance, "issue": history[-500:]}, "", ""
    if operation := telemetry_intent(text):
        return "diagnose_or_reset_appliance", {"appliance": appliance, "operation": operation}, "", ""
    if re.search(r"warranty|guarantee|coverage|service procedure|service manual",current):
        name = "get_warranty" if re.search(r"warranty|guarantee|coverage", current) else "search_sop"
        return name, {"appliance":appliance,"query":text[:400]}, "", ""
    previous = [t["text"] for t in doc["transcript"] if t["speaker"] == "agent"]
    _, question, instruction = CATEGORIES[appliance]
    if not previous or not any(question in turn for turn in previous):
        return None, {}, f"I’m sorry you’re having trouble with your {appliance}. {question}", ""
    if not any(instruction in turn for turn in previous):
        return None, {}, instruction + " Did that resolve the problem?", ""
    return None, {}, "A technical specialist can inspect the appliance in person. Would you like a service visit? If so, what date and time work for you?", ""
