"""Verified device facts and consent checks shared by web voice and the telephone MCP."""
from __future__ import annotations

import hashlib
import json
import re

from fastapi import HTTPException
from vylkor_mcp import ToolError
from vylkor_mcp.categories import CATEGORIES

from .call_outcomes import verified_profile
from .storage import Doc, Store
from .text_intent import appliance_in

# Reject questions about what would happen, negatives and attempts to quote someone else.
DENIED = re.compile(r"\b(?:not|never|don.t|dont|without|no|stop|avoid|cancel|why|how|should|might|maybe|if|instead|said|told|example|either|or)\b|नहीं|मत\s|नको|வேண்டாம்|வேணாம்|వద్దు|కాదు", re.I)
DEFERRED = re.compile(r"\b(?:later|after|tomorrow|when|unless|tonight|at \d|in \d+ (?:seconds?|minutes?|hours?|days?))\b|बाद|कल|जब|பிறகு|பின்னர்|நாளை|తర్వాత|రేపు|వచ్చాక", re.I)
REPORT = re.compile(r"^(?:and |then |and then )?(?:after (?:acknowledg(?:e)?ment|completion|confirmed execution|it (?:finishes|completes))[, ]+)?"
                    r"(?:please )?(?:tell me|report|read back|confirm|give me|let me know) "
                    r"(?:(?:the|its|measured|reset|observed|command|device|latest|actual|execution|elapsed|new|and) )*"
                    r"(?:latency|duration|time|result|outcome|readings|status)(?: in milliseconds)?$", re.I)
PATTERNS = {
    "SOFT_RESET": r"\b(?:soft[ -])?(?:reset|restart|reboot)\b|रीसेट|रीस्टार्ट|ரீசெட்|மீட்டமை|ரீஸ்டார்ட்|రీసెట్|రీస్టార్ట్",
    "POWER_CYCLE": r"\bpower[ -]cycl(?:e|ing)\b|पावर साइ[कक्]ल|பவர் சைக்கிள்|పవర్ సైకిల్",
    "IR_POWER_TOGGLE": r"\b(?:toggle (?:the )?power|(?:ir |infrared )?power toggle)\b|पावर टॉगल|பவர் டாக்கிள்|పవర్ టాగుల్",
    "IR_SET_TEMP": r"\b(?:set|change|adjust)\b.{0,55}(?:\d+|temperature)|तापमान|டிகிரி|வெப்பநிலை|ఉష్ణోగ్రత|డిగ్రీ",
    "IR_SET_MODE": r"\b(?:set|change|switch)\b.{0,60}\bmode\b|मोड|முறை|மோடு|మోడ్",
    "IR_SET_FAN_SPEED": r"\b(?:set|change|adjust)\b.{0,60}\bfan speed\b|पंखे की गति|फैन स्पीड|விசிறி வேகம்|ஃபேன் ஸ்பீடு|ఫ్యాన్ స్పీడ్|ఫ్యాన్ వేగం",
}
ACT = re.compile(r"^(?:(?:yes|okay|ok|please|now|go ahead and|can you|could you|would you|i (?:want (?:you to|a)|(?:explicitly )?(?:authorize|request)(?: you to)?))[ ,.:!\-]*)*(?:(?:send|perform|run|do|apply|issue|set|change|adjust|switch|toggle|power[ -]cycle|(?:soft[ -])?(?:reset|restart|reboot))\b)|(?:करो|कर दो|कर दें|कीजिए|करें|करना है|செய்|பண்ணு|மாற்று|வையுங்கள்|செய்யுங்கள்|చేయి|చేయండి|చెయ్యి|చెయ్యండి|మార్చు|పెట్టు|పెట్టండి)", re.I)
AFFIRM = re.compile(r"^(?:yes(?: please)?|go ahead|please do|do it|हाँ|हां|जी हाँ|हाँ कर दो|ஆமாம்|ஆம்|செய்யுங்கள்|అవును|సరే చేయండి)[.! ]*$", re.I)
VALUES = {
    "cool": ("कूल", "கூல்", "కూల్"), "dry": ("ड्राई", "ட்ரை", "డ్రై"), "fan": ("फैन", "ஃபேன்", "ఫ్యాన్"),
    "auto": ("ऑटो", "ஆட்டோ", "ఆటో"), "low": ("कम", "லோ", "తక్కువ"), "medium": ("मध्यम", "நடுத்தர", "మధ్యస్థ"),
    "high": ("तेज़", "तेज", "அதிக", "ఎక్కువ"),
}


def current_turn(doc: Doc) -> Doc:
    return next((row for row in reversed(doc.get("transcript", [])) if row.get("speaker") == "caller"), {})


def display_name(twin: Doc) -> str:
    return " ".join(str(twin[k]) for k in ("room", "brand", "model", "appliance") if twin.get(k))


def snapshot(twin: Doc) -> Doc:
    readings = twin.get("readings") or {}
    alert = twin.get("activeAlert") or {}
    source = "hardware telemetry probe" if twin.get("probe") else {
        "browser": "browser collector", "ir": "IR bridge", "wifi": "Wi-Fi bridge"
    }.get(str(twin.get("bridgeMode")), "paired bridge")
    result: Doc = {"deviceId": twin["id"], "name": display_name(twin), "appliance": twin["appliance"],
                   "source": source, "online": bool(twin.get("online") and twin.get("keyActive")), "faultCodes": readings.get("fault_codes", []),
                   "observedAt": twin.get("lastSeenAt"), "severity": alert.get("severity") or "",
                   "diagnosis": alert.get("summary") or "", "safetyAdvice": alert.get("advice") or "", "capabilities": twin.get("capabilities", [])}
    for key, label in (("voltage_v", "voltageV"), ("power_watts", "powerWatts"), ("coil_temp_c", "coilTempC")):
        if key in readings:
            result[label] = readings[key]
    return result


def evidence(doc: Doc, appliance: str) -> Doc:
    saved = doc.get("_iotDevice") or {}
    return saved if saved.get("appliance") == appliance and saved.get("observedAt") else {}


def service_note(saved: Doc) -> str:
    if not saved:
        return ""
    measures = [f"{saved[k]} {unit}" for k, unit in (("powerWatts","W"), ("coilTempC","°C coil"), ("voltageV","V")) if k in saved]
    if codes := saved.get("faultCodes"):
        measures.append("fault " + ", ".join(codes[:5]))
    if saved.get("severity"):
        measures.append(saved["severity"])
    return f"{saved['name']} ({saved['source']}), {saved['observedAt']}: " + ", ".join(measures)


def _matches_command(text: str, kind: str, parameters: Doc) -> bool:
    if not re.search(PATTERNS[kind], text, re.I) or DENIED.search(text):
        return False
    if kind == "IR_SET_TEMP":
        value = parameters.get("temperature_c")
        numbers = re.findall(r"(?<![\d.])(?:1[6-9]|2[0-9]|30)(?![\d.])", text)
        target = re.search(r"\bto\s+(1[6-9]|2[0-9]|30)(?![\d.])", text, re.I)
        return type(value) is int and ([str(value)] == numbers or (target is not None and target[1] == str(value)))
    if kind in {"IR_SET_MODE", "IR_SET_FAN_SPEED"}:
        value = parameters.get("mode" if kind == "IR_SET_MODE" else "fan_speed")
        return value in VALUES and (bool(re.search(rf"\b{value}\b", text, re.I)) or any(word in text for word in VALUES[value]))
    return not parameters


def explicit_command(doc: Doc, kind: str, params: Doc) -> bool:
    latest = current_turn(doc)
    utterance = str(latest.get("text", "")).strip().replace("’", "'")
    if not utterance or DENIED.search(utterance):
        return False
    if ACT.search(utterance):
        # A caller can request an immediate action followed by a status report.
        # A timing condition in the action clause itself must never become immediate consent.
        clauses = [clause.strip(" ,") for clause in re.split(r"[.!?।;]+", utterance) if clause.strip(" ,")]
        if not clauses:
            return False
        clause, *following = clauses
        if any(not REPORT.fullmatch(extra) and not re.fullmatch(r"(?:please|now|thank you|thanks)", extra, re.I) for extra in following):
            return False
        if not DEFERRED.search(clause) and _matches_command(clause, kind, params):
            return True
    if not AFFIRM.fullmatch(utterance):
        return False
    # "Yes" applies only to the immediately preceding single, exact spoken offer.
    turns = [r for r in doc.get("transcript", []) if r.get("speaker") in {"caller", "agent"}]
    if len(turns) < 2 or turns[-1] != latest or turns[-2]["speaker"] != "agent":
        return False
    offer = turns[-2]["text"]
    return (bool(re.search(r"\b(?:shall I|would you like me to|want me to|may I|should I)\b|कर दूँ|कर दूं|करूँ|செய்யட்டுமா|చేయనా|చెయ్యనా", offer, re.I))
            and _matches_command(re.sub(r"^\s*should I\b", "shall I", offer, flags=re.I), kind, params))


def conflicting_label(text: str, twin: Doc) -> bool:
    """Reject an English possessive with an unrecognised device qualifier, e.g. 'my attic AC'."""
    aliases = sorted((re.escape(a) for a in CATEGORIES[twin["appliance"]][0]), key=len, reverse=True)
    labels = set(re.findall(r"\w+", display_name(twin).casefold()))
    generic = {"connected", "paired", "smart", "probe", "test", "qa", "bridge", "the", "my", "our", "own"}
    for label in re.finditer(r"\b(?:my|the|our)\s+([\w -]{1,65}?)\s+(?:" + "|".join(aliases) + r")(?!\w)", text.casefold()):
        words = set(re.findall(r"\w+", label[1]))
        if words - labels - generic:
            return True
    return False


def selected(twins: list[Doc], doc: Doc, args: Doc) -> Doc | None:
    text = str(current_turn(doc).get("text", "")).casefold()
    def mentioned(row: Doc) -> bool:
        return any(value and re.search(r"(?<!\w)" + re.escape(str(value).casefold()) + r"(?!\w)", text)
                   for value in (row.get("id"), row.get("room"), row.get("model")))
    named = [row for row in twins if mentioned(row)]
    if len(named) > 1:
        return None
    chosen = named[0] if named else next((row for row in twins if row["id"] == (doc.get("_iotDevice") or {}).get("deviceId")), None)
    if chosen is None and len(twins) == 1:
        chosen = twins[0]
    if args.get("device_id") and (not chosen or args["device_id"] != chosen["id"]):
        return None
    return chosen


async def device_action(store: Store, doc: Doc, args: Doc, sid: str, *, remote: bool = False) -> Doc | None:
    """Return None only for a legacy diagnostic. Real commands always require a selected, previously read twin."""
    from . import iot_gateway as gateway
    if not verified_profile(doc):
        if remote:
            raise ToolError("Verify the caller's owner profile before device control.")
        return None
    owner = doc["customerUid"]
    twins = [row for row in await gateway.list_devices(store, owner) if row["appliance"] == args["appliance"]]
    speaker_turn = current_turn(doc)
    mentioned_category = appliance_in(str(speaker_turn.get("text", "")))
    # "set fan speed" names an AC setting, not a standalone fan.
    if (twins and mentioned_category and mentioned_category != args["appliance"]
            and not (remote and args["operation"] in {"IR_SET_MODE", "IR_SET_FAN_SPEED"} and mentioned_category == "air cooler and fans")):
        raise ToolError("Check which paired appliance the customer selected.")
    if not twins:
        if remote or args.get("device_id") or (doc.get("_iotDevice") or {}).get("appliance") == args["appliance"]:
            raise ToolError("No matching paired device for this customer.")
        return None
    selected_twin = selected(twins, doc, args)
    if selected_twin is None:
        return {"externalId": sid, "state": "needs_input", "success": False,
                "deviceChoices": [{"name": display_name(row), "deviceId": row["id"]} for row in twins],
                "nextAction": "ask_which_room_or_model", "confirmation": "Which room or model do you mean?"}
    did = selected_twin["id"]
    twin = await gateway.get_device(store, owner, did)
    saved = snapshot(twin)
    kind = args["operation"] if remote else {"diagnose": "RUN_DIAGNOSTICS", "soft_reset": "SOFT_RESET"}[args["operation"]]
    result = {"externalId": did, "operation": args["operation"], "provider": "GCP IoT gateway", "sourceMode": saved["source"],
              "iotDevice": saved, "sensorReadings": twin.get("readings", {}), "liveReadingAvailable": bool(saved["online"] and twin.get("readings"))}
    if kind == "RUN_DIAGNOSTICS":
        previous = doc.get("_iotCommand") or {}
        if previous.get("deviceId") == did:
            receipt = await gateway.wait_for_command(store, owner, did, previous["id"], timeout=0)
            result.update(commandStatus=receipt["status"], commandType=receipt["type"])
            if receipt["status"] == "EXECUTED":
                result.update(roundTripMs=receipt["roundTripMs"], resetVerified=receipt["type"] == "SOFT_RESET")
        await store.update(sid, lambda state: state.update(_iotDevice=saved, _iotReadTurn=current_turn(doc).get("id")))
        return {**result, "state": "observed" if result["liveReadingAvailable"] else "offline", "nextAction": (
            "offer_safety_handoff" if saved.get("severity") == "CRITICAL_SAFETY" else
            "offer_technician_visit" if result.get("resetVerified") and (saved["faultCodes"] or saved["severity"] == "HIGH_FAULT") else
            "offer_safe_collector_reset_or_technician" if saved.get("severity") == "HIGH_FAULT" else "explain_measured_facts"),
            "confirmation": service_note(saved) if saved.get("observedAt") else "This device has no measurements yet."}
    turn = current_turn(doc)
    params = {k: args[k] for k in ("temperature_c", "mode", "fan_speed") if k in args}
    if (doc.get("_iotDevice") or {}).get("deviceId") != did or not doc.get("_iotReadTurn") or doc["_iotReadTurn"] == turn.get("id"):
        raise ToolError("Inspect the selected paired device first, then ask the customer to confirm the exact command.")
    if conflicting_label(str(turn.get("text", "")), twin):
        raise ToolError("The requested device name does not match the inspected device.")
    if not explicit_command(doc, kind, params):
        raise ToolError("Explicit consent for this exact device command and setting is required.")
    if not saved["online"] or kind not in saved["capabilities"] or saved["severity"] == "CRITICAL_SAFETY" or doc.get("risks"):
        raise ToolError("Remote control is unavailable for this device in its current safety state.")
    fresh = await store.get(sid)
    if (current_turn(fresh).get("id") != turn.get("id") or fresh.get("risks")
            or fresh.get("status") in {"supervisor","completed","resolved"} or fresh.get("_phoneEnded")
            or fresh.get("agent_state") in {"MUTING_FOR_HUMAN","INACTIVE_HUMAN_CONFERENCE"}):
        raise ToolError("The customer turn changed. Ask for current consent.")
    key = hashlib.sha256(json.dumps([sid, turn.get("id"), did, kind, params], sort_keys=True).encode()).hexdigest()
    try:
        command = await gateway.queue_command(store, owner, did, kind, params, key)
        await store.update(sid, lambda state: state.update(_iotCommand={"id":command["id"], "deviceId":did}))
        command = await gateway.wait_for_command(store, owner, did, command["id"])
    except HTTPException as exc:
        raise ToolError(str(exc.detail)) from exc
    done = command["status"] == "EXECUTED"
    if done:
        updated = await gateway.get_device(store, owner, did)
        saved = snapshot(updated)
        result.update(iotDevice=saved, sensorReadings=command.get("readings") or {}, liveReadingAvailable=saved["online"])
        await store.update(sid, lambda state: state.update(_iotDevice=saved))
    return {**result, "externalId": command["id"], "commandStatus": command["status"], "state": "executed" if done else "unverified",
            "roundTripMs": command.get("roundTripMs") if done else None, "success": done,
            "resetVerified": kind == "SOFT_RESET" and done, "nextAction": (
                "offer_technician_visit" if done and (saved["faultCodes"] or saved["severity"] in {"CRITICAL_SAFETY", "HIGH_FAULT"})
                else "report_acknowledged_measurements" if done else "await_device_acknowledgement"),
            "confirmation": f"{saved['name']} acknowledged {kind}." if done else "The device has not confirmed execution."}
