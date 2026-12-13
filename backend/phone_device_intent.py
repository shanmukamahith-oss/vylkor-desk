"""Strictly recognize caller authorization for a live telephone telemetry command."""
import re

from .device_intent import DENIED, telemetry_intent


def phone_telemetry_intent(text: str) -> str:
    words = text.replace("’", "'").casefold()
    if re.search(r"\b(?:cancel|stop|avoid|factory|breaker|mains|password|account credentials)\b", words):
        return ""
    base = telemetry_intent(words)
    if base == "soft_reset" or DENIED.search(words):
        return base
    # Conversational ASR often separates a first-person authorization from the actual
    # imperative. Only extend the reset grammar for an explicitly named telemetry target.
    for clause in re.split(r"[.!?;]+", words):
        target = re.search(r"\b(?:telemetry (?:collector|node|process|runtime)|browser (?:collector|node))\b", clause)
        if target and (telemetry_intent(clause) == "soft_reset" or re.match(
            r"^\s*i (?:explicitly )?(?:authorize|request) (?:a |the )?(?:soft[ -])?(?:reset|restart|reboot)\b", clause
        )):
            return "soft_reset"
    return base
