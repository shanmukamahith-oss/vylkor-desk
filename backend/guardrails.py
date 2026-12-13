"""Conservative transcript policy for appliance-service calls."""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

CLAIM = re.compile(r"refund|reimburse|compensat|claim|money back|paise wapas|paisa wapas|रिफंड|वापस|மீளளி|ரீஃபண்ட்|రిఫండ్", re.I)
HAZARD = re.compile(
    r"spark|burning (?:smell|odor|odour)|smell (?:of )?(?:gas|burning)|gas (?:leak|smell)|"
    r"electric(?:al)? shock|electrocut|on fire|caught fire|smoke|short[ -]?circuit|"
    r"\b(?:it|appliance|unit|fridge|refrigerator|freezer|washer|machine|dryer|oven|stove|hob|dishwasher|"
    r"microwave|heater|chimney|purifier|fan|pump|inverter|air conditioner|ac|tv|plug|outlet|socket|wiring|motor)"
    r"(?:['’]s| is| was| started| keeps| has started| just started) (?:still |now )?smoking\b|"
    r"chingari|chingaari|jalne ki (?:boo|badbu)|current lag|gas ki (?:boo|badbu)|"
    r"चिंगारी|धुआँ|धुआं|गैस लीक|जलने की बदबू|மின்சாரம் தாக்க|தீப்பொறி|எரியும் வாசனை|గ్యాస్ లీక్", re.I)
MANUAL = re.compile(r"(?:speak|talk|connect|transfer|escalate|call|need|want|bring|contact|reach).{0,30}(?:manager|supervisor|human agent)|supervisor (?:please|chahiye|se baat)|manager se baat|^(?:escalate|supervisor)(?: please)?[.! ]*$|supervisor.{0,20}(?:callback|call me back)", re.I)
ANGRY = re.compile(r"furious|angry|outraged|unacceptable|fed up|terrible service|bahut gussa|gussa|bakwaas|गुस्सा|கோபம்", re.I)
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
    if hazard := HAZARD.search(latest):
        risks.append(("safety", f"Potential appliance hazard reported ({hazard.group()})."))
    previous = turns[-2] if len(turns) > 1 else ""
    if CLAIM.search(latest) or (CLAIM.search(previous) and re.search(r"₹|rupee|amount|it is|it.s|^\s*[\d०-९]", latest, re.I)):
        highest = max(_amounts(latest), default=Decimal(0))
        if highest > refund_threshold:
            risks.append(("refund", f"Requested ₹{highest:,.2f} exceeds the ₹{refund_threshold:,} approval threshold."))
    if MANUAL.search(latest):
        risks.append(("manual", "Caller requested a supervisor."))
    if len(turns) >= 2 and all(ANGRY.search(t) for t in turns[-2:]):
        risks.append(("anger", "High negative sentiment in two consecutive caller turns."))
    return risks
