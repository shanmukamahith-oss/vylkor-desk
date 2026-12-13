"""Interpret a caller's local time-of-day preference without inventing an appointment."""
from __future__ import annotations

from dataclasses import dataclass
import re

_PATTERNS = {
    "morning": r"\bmornings?\b|\bsubah\b|\bkaalai\b|\budayam\b|सुबह|सकाळ|காலை|ఉదయం|పొద్దున|ಬೆಳಗ್ಗೆ|ಬೆಳಿಗ್ಗೆ",
    "afternoon": r"\bafternoons?\b|\b(?:d[ou]pe?har|dopahar|madhyanam|madhyahanam|mathiyam)\b|दोपहर|दुपार|மதிய|பிற்பக|మధ్యాహ్న|మధ్యాన|ಮಧ್ಯಾಹ್ನ",
    "evening": r"\bevenings?\b|\b(?:shaam|sham|maalai|sayantram)\b|शाम|संध्याकाळ|மாலை|సాయంత్ర|ಸಂಜೆ",
    "night": r"\b(?:nights?|overnight|midnight|raat)\b|रात|இரவ|రాత్రి|ರಾತ್ರಿ",
}
_PERIODS = re.compile("|".join(f"(?P<{key}>{expr})" for key, expr in _PATTERNS.items()), re.I)
_BEFORE_NOT = re.compile(r"(?:\bnot|\bno|\bexcept|\bexcluding|\bavoid|other than|apart from)\s+(?:(?:in|the|any)\s+)*$", re.I)
_AFTER_NOT = re.compile(r"^[^,.;!?]{0,10}?(?:नहीं|छोड़कर|வேண்டாம்|தவிர|వద్దు|తప్ప|ಬೇಡ|ಬಿಟ್ಟು|\b(?:nahi|nahi[n]?|vaddu|vendaam)\b)", re.I)


def period_for_hour(hour: int) -> str:
    return "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 17 else "evening" if 17 <= hour < 21 else "night"


@dataclass(frozen=True)
class Daypart:
    include: frozenset[str]
    exclude: frozenset[str]

    @property
    def label(self) -> str:
        names = [key for key in _PATTERNS if key in self.include and key not in self.exclude]
        if names:
            return "_or_".join(names)
        if self.include:
            return "conflicting_periods"
        return "except_" + "_or_".join(key for key in _PATTERNS if key in self.exclude) if self.exclude else ""

    def allows(self, hour: int) -> bool:
        part = period_for_hour(hour)
        return (not self.include or part in self.include) and part not in self.exclude


def requested_daypart(text: str) -> Daypart:
    yes: set[str] = set()
    no: set[str] = set()
    for match in _PERIODS.finditer(text):
        period = match.lastgroup
        if period:
            negative = _BEFORE_NOT.search(text[:match.start()]) or _AFTER_NOT.match(text[match.end():])
            (no if negative else yes).add(period)
    return Daypart(frozenset(yes), frozenset(no))
