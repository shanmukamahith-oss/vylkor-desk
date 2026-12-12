"""Conservative text entry for verified actions using the same tools as voice."""
from __future__ import annotations

from calendar import day_name, month_abbr, month_name
from datetime import date, datetime, time, timedelta
import re

from vylkor_mcp.common import IST, slot_time
from vylkor_mcp.categories import CATEGORIES

from .device_intent import telemetry_intent
from .storage import Doc

APPLIANCES = {alias:name for name,(aliases, _, _) in CATEGORIES.items() for alias in (name.casefold(), *aliases)}
APPLIANCES.update({name: "AC" for name in ("एसी", "ए.सी.", "ஏசி", "ஏ.சி.", "ஏ சி", "ఏసీ", "ఏసి", "ఎసి", "ఏ సీ", "ఏసిలు", "ఏసీలో", "ಎಸಿ", "ಎಸಿ ಯಂತ್ರ")})
CONSENT = re.compile(r"^(?:yes|yeah|yep|sure|ok(?:ay)?|confirm(?:ed)?|please (?:book|schedule|proceed)|go ahead|book it|haan|hanji|ji haan|theek hai|aama|seri|ஆம்|சரி|हाँ|हां|ठीक है)(?:[.! ,]|$)", re.I)
FIXED = re.compile(r"(?:\b(?:works now|working (?:normally|now|again)|(?:is|it's|that) (?:now )?(?:fixed|resolved)|that fixed it|problem is gone|issue is gone|that worked|it works|ab (?:theek|thik) hai|sari aayiduchu)\b|ठीक हो गया|சரி ஆகிவிட்டது)", re.I)
NEGATIVE = re.compile(r"\b(?:no|not|still|never|don't|do not|but|except|isn't|isn.t|cancel|different|instead|maybe|wait|change|unless|if|nahi|nahin|illai)\b|नहीं|இல்லை", re.I)


def confirmed(text: str) -> bool:
    return bool(CONSENT.search(text.strip()) and not NEGATIVE.search(text))


def resolved_text(text: str) -> bool:
    return bool(FIXED.search(text) and not NEGATIVE.search(text) and "?" not in text)

VISIT = re.compile(r"\b(?:book|reserve|schedule|arrange)\b.{0,36}\b(?:visit|appointment|service|dispatch|technician|engineer|specialist)|"
                   r"\b(?:send|bhejo|anuppunga|need)\b.{0,28}\b(?:technician|engineer|specialist)|"
                   r"\b(?:technician|engineer|specialist)\b.{0,32}\b(?:bhej\w*|anupp\w*|venum|chahiye|visit|tomorrow|at)\b", re.I)
# Preserve the caller’s verb in both English and Indic visit requests.
INDIC_VISIT = re.compile(r"भेज दो|भेजना|भेज दीजिए|டெக்னீஷியன்.{0,24}அனுப்ப|டெக்னிஷியன்.{0,24}அனுப்ப|அனுப்புங்க|\bbhej do\b|\banuppung[a-z]*\b", re.I)
CANCEL = re.compile(r"\b(?:cancel|never mind|nevermind|no need (?:for|to)|mat bhej\w*|"
                    r"(?:don't|do not)\s+(?:book|send|schedule|proceed|dispatch))\b", re.I)


def appliance_in(history: str) -> str | None:
    # Live ASR chunks may meet without whitespace ("Deskएसी" or "என்AC").
    # Split script transitions for name matching while preserving the source transcript.
    indic = r"[\u0900-\u0d7f]"
    history = re.sub(rf"(?<=[a-zA-Z])(?={indic})|(?<={indic})(?=[a-zA-Z])", " ", history)
    hits = re.findall(r"(?<!\w)(?:" + "|".join(re.escape(a) for a in sorted(APPLIANCES, key=len, reverse=True)) + r")(?!\w)", history.casefold())
    return APPLIANCES[hits[-1]] if hits else None


HOUR_WORDS = "one two three four five six seven eight nine ten eleven twelve".split()
ORDINALS = (
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth "
    "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth"
).split() + ["twenty " + n for n in "first second third fourth fifth sixth seventh eighth ninth".split()] + ["thirtieth", "thirty first"]
MONTHS = {label.casefold(): number for number in range(1, 13) for label in (month_name[number], month_abbr[number])}
MONTH_WORD = "|".join(sorted(MONTHS, key=len, reverse=True))
DAY_WORD = r"\d{1,2}(?:st|nd|rd|th)?|" + "|".join(sorted(ORDINALS, key=len, reverse=True))
NAMED_DATE = re.compile(
    rf"\b(?:(?P<month>{MONTH_WORD})\.?\s+(?:the\s+)?(?P<day>{DAY_WORD})|"
    rf"(?P<reverse_day>{DAY_WORD})\s+(?:of\s+)?(?P<reverse_month>{MONTH_WORD})\.?)"
    r"\b(?:,?\s+(?P<year>\d{4})\b)?"
)
WEEKDAYS = {word.casefold(): index for index, word in enumerate(day_name)}
CLOCK_WORD = re.compile(r"\b(" + "|".join(HOUR_WORDS) + r")\b")
CLOCK_UNITS = ["", *HOUR_WORDS[:9]]
CLOCK_MINUTES = {word: n for n, word in enumerate(["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
                                             "sixteen", "seventeen", "eighteen", "nineteen"], 10)}
for tens, tens_word in enumerate(("twenty", "thirty", "forty", "fifty"), 2):
    CLOCK_MINUTES.update({(tens_word + " " + unit).strip(): 10 * tens + n for n, unit in enumerate(CLOCK_UNITS)})
CLOCK_MINUTES.update({"oh " + word: n for n, word in enumerate(CLOCK_UNITS) if word})
COMPOUND_CLOCK = re.compile(r"\b(" + "|".join(HOUR_WORDS) + r")\s+(" + "|".join(sorted(CLOCK_MINUTES, key=len, reverse=True)) + r")\b")
STATUS = re.compile(
    r"\b(?:status|track(?:ing)?|update on|what happened to|when is|who is assigned|"
    r"(?:latest|last|recent|existing) (?:service request|ticket|complaint|visit|appointment|booking)|"
    r"(?:ticket|complaint|booking) (?:ka|ki|oda|kya|eppadi)|check (?:my |the )?(?:ticket|complaint|booking))\b"
    r"|(?:स्थिति|நிலை)", re.I
)
REFERENCE = re.compile(r"\b(?:VKT|ESC|VD|ZD)-[a-zA-Z0-9]+\b", re.I)


def dated_text(text: str, today: date) -> tuple[date, str] | None:
    """Return the chosen day and remaining clock text, excluding day and year numerals."""
    weekday = re.search(r"\b(" + "|".join(WEEKDAYS) + r")\b", text)
    named = NAMED_DATE.search(text)
    iso = re.search(r"\b\d{4}-\d\d-\d\d\b", text)
    if named:
        number = named["day"] or named["reverse_day"]
        digit = re.match(r"\d+", number)
        day_of_month = int(digit[0]) if digit else ORDINALS.index(number) + 1
        month = MONTHS[named["month"] or named["reverse_month"]]
        year = int(named["year"]) if named["year"] else today.year + int((month, day_of_month) < (today.month, today.day))
        day = date(year, month, day_of_month)
        text = text[:named.start()] + " " + text[named.end():]
    elif iso:
        day = date.fromisoformat(iso[0])
        text = text[:iso.start()] + " " + text[iso.end():]
    elif re.search(r"day after tomorrow|parso", text):
        day = today + timedelta(days=2)
    elif re.search(r"\b(?:tomorrow|kal|naalai|naale|nalai|na+l+ai?kk?u|nalaikku)\b|कल|நாளை", text):
        day = today + timedelta(days=1)
    elif re.search(r"\b(?:today|aaj|indru)\b|आज|இன்று", text):
        day = today
    elif weekday:
        offset = (WEEKDAYS[weekday[0]] - today.weekday()) % 7
        if offset == 0 and re.search(r"\bnext\s+" + weekday[0], text):
            offset = 7
        day = today + timedelta(days=offset)
    else:
        return None
    if weekday and WEEKDAYS[weekday[0]] != day.weekday():
        return None
    return day, text


def visit_slot(line: str, today: date | None = None) -> str | None:
    """Require an explicit day and an unambiguous service time in India."""
    text = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", line.casefold())
    for word in ("दस", "பத்து", "paththu", "pattu", "das"):
        text = re.sub(r"(?<!\w)" + word + r"(?!\w)", "10", text)
    explicit = re.search(r"\d{4}-\d\d-\d\dt\d\d:\d\d(?::\d\d)?(?:z|[+-]\d\d:\d\d)", text)
    try:
        if explicit:
            return slot_time(explicit[0].upper()).isoformat()
        chosen = dated_text(text, today or datetime.now(IST).date())
    except ValueError:
        return None
    if not chosen:
        return None
    day, text = chosen
    text = COMPOUND_CLOCK.sub(lambda hit: f"{HOUR_WORDS.index(hit[1]) + 1}:{CLOCK_MINUTES[hit[2]]:02d}", text)
    text = CLOCK_WORD.sub(lambda hit: str(HOUR_WORDS.index(hit[0]) + 1), text)
    text = re.sub(r"\bnoon\b", "12 pm", text)
    text = re.sub(r"\bmidnight\b", "12 am", text)
    if re.search(r"\b(?:either|or|between)\b", text):
        return None
    text = re.sub(r"([ap])\s*\.\s*m\b\.?", r"\1m", text)
    clocks = list(re.finditer(r"(?<![\d:-])\b(\d{1,2})(?::(\d\d))?\s*(am|pm|baje|mani)?(?![\d:-])", text))
    for clock in reversed(clocks):
        hour, minute, mark = int(clock[1]), int(clock[2] or 0), (clock[3] or "").replace(".", "")
        if not mark or mark in {"baje", "mani"}:
            if re.search(r"morning|subah|kaalai|सुबह|காலை", text):
                mark = "am"
            elif re.search(r"evening|shaam|afternoon|maalai|शाम|மாலை", text):
                mark = "pm"
            elif not clock[2] or 1 <= hour <= 12:
                continue
        if mark in {"am", "pm"}:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if mark == "pm" else 0)
        if hour <= 23 and minute <= 59:
            return datetime.combine(day, time(hour, minute), IST).isoformat()
    return None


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
    if CANCEL.search(text):
        return None, {}, "I have stopped this request. You can check an existing ticket in My Tickets & Bookings.", ""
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
    if re.search(r"\b(?:open|create|raise|file|lodge|register)\b.{0,28}\b(?:complaint|ticket)\b", current):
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
