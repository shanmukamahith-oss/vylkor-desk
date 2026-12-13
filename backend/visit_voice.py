"""Local-language appointment readbacks derived from a confirmed customer receipt."""
from datetime import datetime
from zoneinfo import ZoneInfo

from .phone_periods import period_for_hour
from .storage import Doc

IST = ZoneInfo("Asia/Kolkata")
# Native words for whole hours keep provider identifiers and English AM/PM out of speech.
SPEECH = {
    "te": (("ఈ రోజు", "రేపు", "ఎల్లుండి"), "జనవరి ఫిబ్రవరి మార్చి ఏప్రిల్ మే జూన్ జూలై ఆగస్టు సెప్టెంబరు అక్టోబరు నవంబరు డిసెంబరు",
           "ఒంటి రెండు మూడు నాలుగు ఐదు ఆరు ఏడు ఎనిమిది తొమ్మిది పది పదకొండు పన్నెండు",
           ("ఉదయం", "మధ్యాహ్నం", "సాయంత్రం", "రాత్రి"), "౦౧౨౩౪౫౬౭౮౯",
           "{day} {period} {hour} గంటలకు మీ ఇంటికి టెక్నీషియన్ వచ్చే సమయం ఖరారైంది.", " మీకు ఈమెయిల్ కూడా పంపాం."),
    "hi": (("आज", "कल", "परसों"), "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर",
           "एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह",
           ("सुबह", "दोपहर", "शाम", "रात"), "०१२३४५६७८९",
           "{day} {period} {hour} बजे आपके घर तकनीशियन आएँगे।", " हमने आपको ईमेल भी भेज दिया है।"),
    "ta": (("இன்று", "நாளை", "நாளை மறுநாள்"), "ஜனவரி பிப்ரவரி மார்ச் ஏப்ரல் மே ஜூன் ஜூலை ஆகஸ்ட் செப்டம்பர் அக்டோபர் நவம்பர் டிசம்பர்",
           "ஒரு இரண்டு மூன்று நான்கு ஐந்து ஆறு ஏழு எட்டு ஒன்பது பத்து பதினொன்று பன்னிரண்டு",
           ("காலை", "மதியம்", "மாலை", "இரவு"), "௦௧௨௩௪௫௬௭௮௯",
           "{day} {period} {hour} மணிக்கு உங்கள் வீட்டுக்குத் தொழில்நுட்பர் வருவார்.", " உங்களுக்கு மின்னஞ்சலும் அனுப்பிவிட்டோம்."),
    "kn": (("ಇಂದು", "ನಾಳೆ", "ನಾಡಿದ್ದು"), "ಜನವರಿ ಫೆಬ್ರವರಿ ಮಾರ್ಚ್ ಏಪ್ರಿಲ್ ಮೇ ಜೂನ್ ಜುಲೈ ಆಗಸ್ಟ್ ಸೆಪ್ಟೆಂಬರ್ ಅಕ್ಟೋಬರ್ ನವೆಂಬರ್ ಡಿಸೆಂಬರ್",
           "ಒಂದು ಎರಡು ಮೂರು ನಾಲ್ಕು ಐದು ಆರು ಏಳು ಎಂಟು ಒಂಬತ್ತು ಹತ್ತು ಹನ್ನೊಂದು ಹನ್ನೆರಡು",
           ("ಬೆಳಿಗ್ಗೆ", "ಮಧ್ಯಾಹ್ನ", "ಸಂಜೆ", "ರಾತ್ರಿ"), "೦೧೨೩೪೫೬೭೮೯",
           "{day} {period} {hour} ಗಂಟೆಗೆ ನಿಮ್ಮ ಮನೆಗೆ ತಂತ್ರಜ್ಞರು ಬರುತ್ತಾರೆ.", " ನಿಮಗೆ ಇಮೇಲ್ ಕೂಡ ಕಳಿಸಿದ್ದೇವೆ."),
}


def appointment_readback(result: Doc, name: str, lang: str, now: datetime) -> str:
    if lang not in SPEECH:
        return ""
    slot = result.get("slot") if result.get("bookingVerified") else None
    if not slot and name == "get_ticket_status" and result.get("found"):
        # Only the owner's returned confirmed booking row can ground a read-only recap.
        bookings = {r["slot"] for r in result.get("records", []) if isinstance(r, dict)
                    and r.get("kind") == "booking" and r.get("slot")
                    and str(r.get("status", "")).lower() in {"scheduled", "booked", "confirmed"}}
        if len(bookings) == 1:
            slot = bookings.pop()
    if not isinstance(slot, str):
        return ""
    try:
        date = datetime.fromisoformat(slot)
        if date.tzinfo is None:
            return ""
        date = date.astimezone(IST)
    except ValueError:
        return ""
    if date < now.astimezone(IST):
        return ""
    day, period, hour = native_date_time(date, lang, now)
    template, email_phrase = SPEECH[lang][-2:]
    text = template.format(day=day, hour=hour, period=period)
    return text + (email_phrase if result.get("customerEmailSent") is True else "")


def native_date_time(date: datetime, lang: str, now: datetime) -> tuple[str, str, str]:
    relative, months, hours, periods, digits, _, _ = SPEECH[lang]
    distance = (date.date() - now.astimezone(IST).date()).days
    numbers = str.maketrans("0123456789", digits)
    day = relative[distance] if 0 <= distance < len(relative) else f"{months.split()[date.month - 1]} {str(date.day).translate(numbers)}"
    h = date.hour
    period = periods[("morning", "afternoon", "evening", "night").index(period_for_hour(h))]
    hour = hours.split()[(h - 1) % 12] if not date.minute else f"{h % 12 or 12}:{date.minute:02d}".translate(numbers)
    return day, period, hour


def localize_appointment_times(payload: Doc, lang: str, now: datetime) -> None:
    """Attach spoken clocks to the model's copy. Keep provider slot IDs unmodified."""
    if lang not in SPEECH:
        return
    suffix = {"hi":"बजे", "te":"గంటలకు", "ta":"மணிக்கு", "kn":"ಗಂಟೆಗೆ"}[lang]
    rows = list(payload.get("slots", []))
    if payload.get("slot") and payload.get("status") == "scheduled":
        rows.append(payload)
    for row in rows:
        try:
            value = datetime.fromisoformat(row["slot"])
        except (KeyError, TypeError, ValueError):
            continue
        if value.tzinfo is None:
            continue
        day, period, hour = native_date_time(value.astimezone(IST), lang, now)
        row.update(localTime=f"{period} {hour} {suffix}", spokenDate=day)
        if row is payload:
            row["localDay"] = day
            row["localDate"] = value.astimezone(IST).date().isoformat()
