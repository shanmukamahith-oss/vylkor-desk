"""Canonical subscriber identity and public Google telephony configuration."""
import os
import re


def canonical_phone(value: str) -> str:
    text = value.strip().removeprefix("tel:")
    if len(text) > 45 or not re.fullmatch(r"[+0-9(). -]+", text):
        return ""
    number = re.sub(r"[(). -]", "", text)
    if number.startswith("00"):
        number = "+" + number[2:]
    elif re.fullmatch(r"[6-9][0-9]{9}", number):
        number = "+91" + number
    elif re.fullmatch(r"(?:91[6-9][0-9]{9}|1[2-9][0-9]{9})", number):
        number = "+" + number
    return number if re.fullmatch(r"\+[1-9][0-9]{7,14}", number) else ""


def public_phones() -> dict[str, str | None]:
    us = canonical_phone(os.getenv("US_HOTLINE_NUMBER") or os.getenv("VYLKOR_US_HOTLINE") or "")
    india = canonical_phone(os.getenv("INDIA_HOTLINE_NUMBER", ""))
    sip = os.getenv("INDIA_SIP_URI", "").strip()
    return {
        "hotline": us if re.fullmatch(r"\+1[2-9][0-9]{9}", us) else None,
        "indiaHotline": india if re.fullmatch(r"\+91[0-9]{10}", india) else None,
        "indiaSipUri": sip if re.fullmatch(r"sips?:[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", sip) else None,
    }
