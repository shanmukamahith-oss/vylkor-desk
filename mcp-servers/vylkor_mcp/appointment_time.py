"""Normalize local calendar requests using the recorded India date."""
from calendar import day_name, month_abbr, month_name
from datetime import date, datetime, time, timedelta
import re
import unicodedata

from .common import IST, slot_time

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
# Native ASR can emit a weekday and month in script, then an Arabic numeral with a local ordinal suffix.
_NATIVE_MONTHS = (
    ("जनवरी","జనవరి","ஜனவரி"), ("फरवरी","फ़रवरी","ఫిబ్రవరి","பிப்ரவரி"), ("मार्च","మార్చి","மார்ச்"),
    ("अप्रैल","ఏప్రిల్","ஏப்ரல்"), ("मई","మే","மே"), ("जून","జూన్","ஜூன்"), ("जुलाई","జూలై","ஜூலை"),
    ("अगस्त","ఆగస్టు","ஆகஸ்ட்"), ("सितंबर","सितम्बर","సెప్టెంబర్","సెప్టెంబరు","செப்டம்பர்"),
    ("अक्टूबर","అక్టోబర్","అక్టోబరు","அக்டோபர்"), ("नवंबर","नवम्बर","నవంబర్","నవంబరు","நவம்பர்"),
    ("दिसंबर","दिसम्बर","డిసెంబర్","డిసెంబరు","டிசம்பர்"),
)
_NATIVE_DAYS = (
    ("सोमवार","సోమవారం","திங்கட்கிழமை"), ("मंगलवार","మంగళవారం","செவ்வாய்க்கிழமை"),
    ("बुधवार","బుధవారం","புதன்கிழமை"), ("गुरुवार","बृहस्पतिवार","గురువారం","வியாழக்கிழமை"),
    ("शुक्रवार","శుక్రవారం","வெள்ளிக்கிழமை"), ("शनिवार","శనివారం","சனிக்கிழமை"), ("रविवार","ఆదివారం","ஞாயிற்றுக்கிழமை"),
)
_NATIVE_CALENDAR = {label: month_name[i].casefold() for i, labels in enumerate(_NATIVE_MONTHS, 1) for label in labels}
_NATIVE_CALENDAR.update({name: day_name[i].casefold() for i, names in enumerate(_NATIVE_DAYS) for name in names})
_NATIVE_CALENDAR_PATTERN = re.compile(r"(?<!\w)(" + "|".join(sorted(_NATIVE_CALENDAR, key=len, reverse=True)) + r")(?!\w)")
CLOCK_WORD = re.compile(r"\b(" + "|".join(HOUR_WORDS) + r")\b")
CLOCK_UNITS = ["", *HOUR_WORDS[:9]]
CLOCK_MINUTES = {word: n for n, word in enumerate(["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
                                             "sixteen", "seventeen", "eighteen", "nineteen"], 10)}
for tens, tens_word in enumerate(("twenty", "thirty", "forty", "fifty"), 2):
    CLOCK_MINUTES.update({(tens_word + " " + unit).strip(): 10 * tens + n for n, unit in enumerate(CLOCK_UNITS)})
CLOCK_MINUTES.update({"oh " + word: n for n, word in enumerate(CLOCK_UNITS) if word})
COMPOUND_CLOCK = re.compile(r"\b(" + "|".join(HOUR_WORDS) + r")\s+(" + "|".join(sorted(CLOCK_MINUTES, key=len, reverse=True)) + r")\b")
def dated_text(text: str, today: date) -> tuple[date, str] | None:
    """Return the chosen day and remaining clock text, excluding day and year numerals."""
    text = _NATIVE_CALENDAR_PATTERN.sub(lambda hit: _NATIVE_CALENDAR[hit[0]], text)
    text = re.sub(r"(?<=\d)(?:వ|ஆம்|ஆவது|वीं|वाँ|वें)(?=\s|$|[,.;])", "", text)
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
    elif re.search(r"day after tomorrow|parso|ఎల్లుండి", text):
        day = today + timedelta(days=2)
    elif re.search(r"\b(?:tomorrow|kal|repu|rēpu|naalai|naale|nalai|na+l+ai?kk?u|nalaikku)\b|कल|நாளை|రేపు", text):
        day = today + timedelta(days=1)
    elif re.search(r"\b(?:today|tonight|aaj|indru)\b|आज|இன்று|ఈ\s*రోజు|ఇవాళ", text):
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
    # A speaker may explicitly correct an earlier alternative within the same turn.
    text = re.split(r"\bi mean\b|నా ఉద్దేశం", text)[-1]
    for word in ("दस", "பத்து", "పది", "paththu", "pattu", "das"):
        text = re.sub(r"(?<!\w)" + word + r"(?!\w)", "10", text)
    explicit = re.search(r"(?<!\d)\d{4}-\d\d-\d\d[t ]\d\d:\d\d(?::\d\d)?(?:z|[+-]\d\d:\d\d)?(?![\d:])", text)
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
    text = re.sub("ఐదు", "5", text)
    text = re.sub("పన్నెండు", "12", text)
    text = re.sub(r"\bnoon\b", "12 pm", text)
    text = re.sub(r"\bmidnight\b", "12 am", text)
    if re.search(r"\b(?:either|or|between)\b", text):
        return None
    text = re.sub(r"([ap])\s*\.\s*m\b\.?", r"\1m", text)
    clocks = list(re.finditer(r"(?<![\d:-])\b(\d{1,2})(?::(\d\d))?\s*(am|pm|baje|mani)?(?![\d:-])", text))
    choices: set[tuple[int, int]] = set()
    for clock in clocks:
        # In Indic ASR, a combining vowel mark before a model digit creates a regex word boundary.
        preceding = text[clock.start() - 1] if clock.start() else ""
        if preceding and (preceding.isalnum() or unicodedata.category(preceding).startswith("M")):
            continue
        # A bare room, model or ticket number is not a service time.
        if not (clock[2] or clock[3]) and re.search(
            r"(?:\b(?:model|room|version|reference|ticket|number|code|unit|floor|option)|मॉडल|कक्ष|मॉडल नंबर|మోడల్|గది|மாடல்|அறை)\s*#?\s*$",
            text[:clock.start()],
        ):
            continue
        hour, minute, mark = int(clock[1]), int(clock[2] or 0), (clock[3] or "").replace(".", "")
        if not mark or mark in {"baje", "mani"}:
            if re.search(r"morning|subah|kaalai|सुबह|காலை|ఉదయం|పొద్దు|ఉదయాన్న|poddu|udayam", text):
                mark = "am"
            elif re.search(r"evening|tonight|shaam|afternoon|maalai|शाम|மாலை|సాయంత్ర|మధ్యాహ్న|రాత్రి|sayantram|madhyan", text):
                mark = "pm"
            elif not clock[2] or 1 <= hour <= 12:
                continue
        if mark in {"am", "pm"}:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if mark == "pm" else 0)
        if hour <= 23 and minute <= 59:
            choices.add((hour, minute))
    if len(choices) == 1:
        hour, minute = choices.pop()
        return datetime.combine(day, time(hour, minute), IST).isoformat()
    return None
