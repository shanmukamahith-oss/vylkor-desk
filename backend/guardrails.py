"""Conservative transcript policy for appliance-service calls."""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

from .call_menu import selected_option

CLAIM = re.compile(r"refund|reimburse|compensat|claim|money back|paise wapas|paisa wapas|रिफंड|वापस|மீளளி|ரீஃபண்ட்|రిఫండ్", re.I)
HAZARD = re.compile(
    r"spark|burning (?:smell|odor|odour)|smell (?:of )?(?:gas|burning)|gas (?:leak|smell)|"
    r"electric(?:al)? shock|electrocut|on fire|caught fire|smoke|short[ -]?circuit|"
    r"\b(?:it|appliance|unit|fridge|refrigerator|freezer|washer|machine|dryer|oven|stove|hob|dishwasher|"
    r"microwave|heater|chimney|purifier|fan|pump|inverter|air conditioner|ac|tv|plug|outlet|socket|wiring|motor)"
    r"(?:['’]s| is| was| started| keeps| has started| just started) (?:still |now )?smoking\b|"
    r"chingari|chingaari|jalne ki (?:boo|badbu)|current lag|gas ki (?:boo|badbu)|"
    r"चिंगारी|धुआँ|धुआं|गैस लीक|जलने की बदबू|மின்சாரம் தாக்க|தீப்பொறி|எரியும் வாசனை|புகை|గ్యాస్ లీక్|గ్యాస్ వాసన|పొగ|నిప్పురవ్వ|కాలిన వాసన|కరెంట్ షాక్|ಗ್ಯಾಸ್ ಸೋರಿಕೆ|ಅನಿಲದ ವಾಸನೆ|ಹೊಗೆ|ಕಿಡಿಗಳು", re.I)
MANUAL = re.compile(
    r"(?:^|[.!?;,]\s*)(?:please\s+)?(?:let me (?:speak|talk) (?:with|to)|"
    r"(?:I (?:need|want|would like)(?: to (?:speak|talk) (?:to|with))?|get me|bring in)|"
    r"(?:can|could|may) I (?:speak|talk) (?:to|with)) (?:a |the |your )?(?:manager|supervisor|human agent)"
    r"(?: now| right (?:away|now)| please)?[.!? ]*$|^(?:supervisor (?:please|chahiye|se baat)|manager se baat)[.!? ]*$", re.I)
STAFF = r"manager|supervisor|specialist|senior technician|human agent|సీనియర్|సూపర్వైజ|పర్యవేక్ష|నిపుణు|वरिष्ठ|पर्यवेक्षक|சீனியர்|மேற்பார்வை|ಮೇಲ್ವಿಚಾರ"
REFUSAL = re.compile(
    r"\b(?:do not|don['’]?t|never|without|no need|no thanks|would rather not)\b[^.!?;]{0,67}(?:" + STAFF + r")"
    r"|\bno (?:more |other )?(?:" + STAFF + r")"
    r"|(?:" + STAFF + r").{0,58}(?:వద్దు|అడగొద్దు|వద్దని|అడగకండి|చేయొద్దు|नहीं|मत |வேண்டாம்|ಬೇಡ)", re.I)


def priority_declined(text: str) -> bool:
    return bool(REFUSAL.search(text))


def priority_kind(turns: list[str], threshold: int = 5000) -> str:
    """Authorize a model handoff against this caller turn, never against generated tool arguments."""
    if not turns:
        return ""
    kinds = dict(evaluate(turns, threshold))
    if "safety" in kinds or "refund" in kinds:
        return "safety" if "safety" in kinds else "refund"
    if priority_declined(turns[-1]):
        return ""
    return {"5": "specialist", "6": "manual"}.get(selected_option(turns[-1]), "manual" if "manual" in kinds else "")


AMOUNT = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)[ \t]*(k\b|thousand\b|lakh\b|hazaar\b|hazar\b|हज़ार|हजार)?", re.I)
WORDS = dict(zip("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), range(1, 20)))
WORDS.update(dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10))))
WORDS.update({"ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "chhe": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10})
SCALES = {"hundred": 100, "sau": 100, "thousand": 1000, "hazar": 1000, "hazaar": 1000, "lakh": 100000}


def _amounts(phrase: str) -> list[Decimal]:
    values = []
    for m in AMOUNT.finditer(phrase):
        suffix = (m.group(2) or "").lower()
        factor = 100000 if suffix == "lakh" else 1000 if suffix else 1
        values.append(Decimal(m.group(1).replace(",", "")) * factor)
    subtotal = total = 0
    for word in re.findall(r"[a-z]+", phrase.lower()) + [""]:
        if word in WORDS:
            subtotal += WORDS[word]
        elif word in SCALES:
            scale = SCALES[word]
            if scale == 100:
                subtotal = max(1, subtotal) * scale
            else:
                total += max(1, subtotal) * scale
                subtotal = 0
        elif word != "and":
            values.append(Decimal(subtotal + total))
            subtotal = total = 0
    return values


def evaluate(turns: list[str], refund_threshold: int = 5000) -> list[tuple[str, str]]:
    if not turns:
        return []
    latest = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in turns[-1])
    risks = []
    for hazard in HAZARD.finditer(latest):
        before = latest[max(0, hazard.start() - 45):hazard.start()]
        if re.search(r"(?:\b(?:no|without|never|isn['’]?t|not|no sign of|no signs of)\s+(?:any\s+)?)(?:(?:smoke|sparks?|gas smell)(?:,? (?:or|and) |, ))*$", before, re.I):
            continue
        if re.match(r"\s*(?:detector|alarm)\b", latest[hazard.end():], re.I) and not re.search(r"going off|sounding|beeping", latest[hazard.end():], re.I):
            continue
        if re.match(r"[^.!?;,]{0,14}(?:లేదు|రావట్లేదు|नहीं|இல்லை|ಇಲ್ಲ)", latest[hazard.end():]):
            continue
        risks.append(("safety", f"Potential appliance hazard reported ({hazard.group()})."))
        break
    previous = turns[-2] if len(turns) > 1 else ""
    claim_declined = re.search(r"(?:\bno |don['’]?t (?:need|want|request) (?:a )?|not (?:requesting|asking for) (?:a )?)refund", latest, re.I)
    if not claim_declined and (CLAIM.search(latest) or (CLAIM.search(previous) and re.search(r"₹|rupee|amount|it is|it.s|^\s*[\d०-९]", latest, re.I))):
        amount_text = re.sub(r"(?i)\b(?:model|reference|ticket|case|order|invoice)(?: number| id)?[ #:-]*[A-Z]*[0-9-]+", "", latest)
        highest = max(_amounts(amount_text), default=Decimal(0))
        if highest > refund_threshold:
            risks.append(("refund", f"Requested ₹{highest:,.2f} exceeds the ₹{refund_threshold:,} approval threshold."))
    if (MANUAL.search(latest) or selected_option(latest) == "6") and not priority_declined(latest):
        risks.append(("manual", "Caller requested a supervisor."))
    return risks
