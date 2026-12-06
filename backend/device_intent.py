"""Recognize explicit caller requests to inspect or restart a linked telemetry node."""
import re

RESET = re.compile(r"\b(?:reset|restart|reboot)\b|रीसेट|ரீசெட்", re.I)
DENIED = re.compile(r"\b(?:not|never|don.t|dont|cannot|without|no|why|how|should|might|maybe|if)\b|नहीं|मत\s|வேண்டாம்", re.I)
INSPECT = re.compile(r"\b(?:telemetry|sensors?|diagnostic(?:s)?|diagnose|inspect|readings?|check (?:my|the) (?:connected |smart )?(?:ac|device|appliance))\b|सेंसर|சென்சார்", re.I)


def telemetry_intent(text: str) -> str:
    if RESET.search(text) and not DENIED.search(text):
        if re.search(r"^(?:(?:yes|okay|ok|please|can you|could you|go ahead and|i (?:want|authorize) you to)[ ,.!]*)*(?:soft[ -])?(?:reset|restart|reboot)\b|(?:रीसेट (?:करो|कर दो)|ரீசெட் (?:செய்|பண்ணு))", text.strip(), re.I):
            return "soft_reset"
    if re.search(r"\b(?:do not|don't|never|skip|without)\s+(?:check|read|diagnos|inspect|test)|\bno\s+(?:diagnostic|sensor check)", text, re.I):
        return ""
    reported_fault = re.search(r"\b(?:remote|sensors?)\b.{0,30}\b(?:not (?:working|responding)|stopped working|unresponsive|failed)\b", text, re.I)
    return "diagnose" if reported_fault or (INSPECT.search(text) and not DENIED.search(text)) else ""
