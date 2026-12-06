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
APPLIANCES.update({name: "AC" for name in ("एसी", "ए.सी.", "ஏசி", "ஏ.சி.", "ஏ சி")})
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
# A visit request in either script still requires the separate prepared-offer confirmation.
INDIC_VISIT = re.compile(r"भेज दो|भेजना|भेज दीजिए|டெக்னீஷியன்.{0,24}அனுப்ப|டெக்னிஷியன்.{0,24}அனுப்ப|அனுப்புங்க|\bbhej do\b|\banuppung[a-z]*\b", re.I)
CANCEL = re.compile(r"\b(?:cancel|never mind|nevermind|no need (?:for|to)|mat bhej\w*|"
                    r"(?:don't|do not)\s+(?:book|send|schedule|proceed|dispatch))\b", re.I)


def appliance_in(history: str) -> str | None:
    # Live ASR chunks may meet without whitespace ("Deskएसी" or "என்AC").
    # Split script transitions for name matching while preserving the source transcript.
    indic = r"[\u0900-\u097f\u0b80-\u0bff]"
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
        return None, {}, greeting + " Vylkor Desk services ACs, fridges, TVs, washers, microwaves, water purifiers, water heaters, chimneys and hobs, dishwashers, coolers and fans, inverters and UPS units, and motors and pumps. Which appliance needs attention?", ""
    if operation := telemetry_intent(text):
        return "diagnose_or_reset_appliance", {"appliance": appliance, "operation": operation}, "", ""
    if re.search(r"warranty|guarantee|coverage|service procedure|service manual",current):
        name = "get_warranty" if re.search(r"warranty|guarantee|coverage", current) else "search_sop"
        return name, {"appliance":appliance,"query":text[:400]}, "", ""
    if re.search(r"(?:open|create|raise|file).{0,20}ticket", current):
        return "create_ticket", {"appliance":appliance, "issue":text[:500]}, "", ""
    previous = [t["text"] for t in doc["transcript"] if t["speaker"] == "agent"]
    _, question, instruction = CATEGORIES[appliance]
    if not previous or not any(question in turn for turn in previous):
        return None, {}, question, ""
    if not any(instruction in turn for turn in previous):
        return None, {}, instruction + " Did that resolve the problem?", ""
    return None, {}, "A technical specialist can inspect the appliance in person. Would you like a service visit? If so, what date and time work for you?", ""
