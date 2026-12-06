"""Customer-originated menu selections and opt-in telephone forwarding."""
import os
import re
import unicodedata

OPTIONS = {"1": "Appliance troubleshooting and repair", "2": "Book a technical specialist visit",
           "3": "Check complaint or ticket status", "4": "Smart appliance diagnostics and soft reset",
           "5": "Talk to a technical specialist", "0": "Escalate and forward to a supervisor"}
TARGETS = {"5": "specialist", "0": "supervisor"}
SECRETS = {"specialist": "TECHNICAL_SPECIALIST_FORWARD_NUMBER", "supervisor": "SUPERVISOR_FORWARD_NUMBER"}
ALIASES = {
    "1": ("repair", "troubleshoot", "troubleshooting", "repair troubleshoot"),
    "2": ("book technician", "book a technician", "book a visit", "schedule a technician", "technician book karo", "technician visit book pannunga", "technician ni book cheyandi"),
    "3": ("track complaint", "track my complaint", "ticket status", "check ticket status", "complaint status bataiye", "complaint status sollunga", "complaint status cheppandi"),
    "4": ("smart diagnostics", "live smart diagnostics", "soft reset"),
    "5": ("talk to specialist", "talk to a specialist", "specialist se baat karni hai", "स्पेशलिस्ट से बात करनी है", "specialist se connect karo", "specialist kitta pesanum", "specialist tho matladali"),
    "0": ("supervisor", "escalate", "supervisor se baat karni hai", "सुपरवाइजर से बात करनी है", "supervisor se connect karo", "supervisor kitta pesanum", "supervisor tho matladali"),
}
DIGITS = dict(zip("zero one two three four five".split(), "012345"))
OFFER = re.compile(r"still (?:doesn.?t|does not|isn.?t|not|won.?t) work|didn.?t (?:work|help)|already tried|too complicated|not comfortable|(?:want|need|talk to|speak to) (?:to (?:talk|speak) to )?(?:a |an )?(?:human|person)|frustrat|angry|outraged|furious|gussa|unacceptable|fed up|not fixed|not resolved|kaam nahi|work aagala", re.I)


def selected_option(text: str, *, offered: bool = False) -> str:
    """Only an affirmative, completed customer utterance can authorize a target."""
    clean = unicodedata.normalize("NFKC", text.strip()).casefold().strip(" ,.!?।")
    clean = re.sub(r"^(?:yes[, ]+|please[, ]+|i(?:'d| would) like (?:to )?|i want to |can you |could you )+", "", clean)
    clean = re.sub(r"[, ]+please$", "", clean)
    digit = re.fullmatch(r"(?:(?:option|press|number|choose|select)\s+)?([0-5]|zero|one|two|three|four|five)", clean)
    if digit:
        return DIGITS.get(digit[1], digit[1])
    for option, phrases in ALIASES.items():
        if clean in phrases or clean == OPTIONS[option].casefold():
            return option
    target = re.fullmatch(r"(?:(?:talk|speak) to|(?:connect|transfer|forward)(?: my call| me)? to) (?:your |our |a |the )?(technical specialist|technician|specialist|supervisor|manager)(?: now| right away)?", clean)
    if target:
        return "0" if target[1] in {"supervisor", "manager"} else "5"
    if offered:
        if clean in {"technical specialist", "specialist", "the specialist", "technician"}:
            return "5"
        if clean in {"the supervisor", "manager"}:
            return "0"
        if clean in {"continue", "continue with vylkor desk", "stay with you", "no thanks", "neither"}:
            return "continue"
    return ""


def forwarding_phone(target: str) -> str:
    number = os.getenv(SECRETS.get(target, "VYLKOR_NO_FORWARD_NUMBER"), "").strip()
    return number if re.fullmatch(r"\+[1-9][0-9]{7,14}", number) else ""
