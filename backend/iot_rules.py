"""Engineering screens for the gateway's 230 V service profile."""
from .storage import Doc

SAFETY_CODES = ("GAS_LEAK", "EARTH_FAULT", "SHORT_CIRCUIT", "OVERHEAT")
COOLING_CODES = {"E4", "E6", "F1", "CH05"}
COOLERS = {"ac", "refrigerator"}


def classify(device: Doc, readings: Doc) -> Doc:
    def result(severity: str, code: str, summary: str, advice: str = "") -> Doc:
        return dict(severity=severity, code=code, summary=summary, advice=advice)

    faults = set(readings.get("fault_codes") or [])
    voltage = readings.get("voltage_v")
    safety = next((code for code in SAFETY_CODES if code in faults), "")
    if not safety and voltage is not None and not 180 <= voltage <= 260:
        safety = "VOLTAGE_RANGE"
    if safety == "GAS_LEAK":
        return result("CRITICAL_SAFETY", safety, "The bridge reports a possible gas leak.",
                      "Leave the area immediately. Leave switches, plugs and breakers untouched. Call the gas emergency service from outside.")
    if safety:
        return result("CRITICAL_SAFETY", safety, "The bridge reports an electrical safety hazard.",
                      "Keep away from the appliance. If the breaker is safely accessible from a dry, unaffected location, switch off the supply there. "
                      "For smoke, fire, suspected gas or an unsafe approach, leave the area and call local emergency services from a safe place.")
    cooling = device.get("appliance", "").casefold() in COOLERS
    powered = readings.get("power_state") == "on"
    watts, coil = readings.get("power_watts"), readings.get("coil_temp_c")
    if cooling and (faults & COOLING_CODES or (powered and watts is not None and 15 <= watts <= 95)
                    or (readings.get("mode") in {"cool", "cooling"} and coil is not None and coil > 24)):
        return result("HIGH_FAULT", "COOLING_FAULT", "These measurements can indicate that the compressor has not started or cooling is impaired.",
                      "Check the operating mode and model-specific fault display. A technician can confirm the cause.")
    current, rating = readings.get("compressor_current_a"), readings.get("rated_compressor_current_a")
    if current is not None and rating and current > rating * 1.15:
        return result("WARNING", "CURRENT_HIGH", "Compressor current exceeds the reported nameplate current by more than 15%.",
                      "If the reading persists after startup, arrange a technician check.")
    if readings.get("filter_life_pct", 100) <= 10:
        return result("WARNING", "FILTER_SERVICE", "The bridge reports 10% or less filter life.", "Check the manufacturer's maintenance instructions.")
    if readings.get("wifi_rssi_dbm", 0) < -82:
        return result("WARNING", "WEAK_WIFI", "The Wi-Fi signal is weak.", "Check the bridge's connection.")
    return result("HEALTHY", "", "No alert threshold was crossed in this sample.")


def clears_alert(device: Doc, readings: Doc, previous: Doc) -> bool:
    """Absence of a measurement in a sparse packet is not evidence of recovery."""
    code = previous.get("code")
    if previous.get("severity") == "CRITICAL_SAFETY":
        return bool(not device.get("safetyLock") and readings.get("fault_codes") == []
                    and 180 <= readings.get("voltage_v", -1) <= 260
                    and (device.get("probe") or readings.get("local_interlock_ok") is True))
    if code == "COOLING_FAULT":
        return bool(readings.get("fault_codes") == [] and readings.get("power_state") == "on"
                    and readings.get("mode") in {"cool", "cooling"} and readings.get("power_watts", 0) > 95
                    and readings.get("coil_temp_c", 999) <= 24)
    return {"CURRENT_HIGH": {"compressor_current_a", "rated_compressor_current_a"},
            "FILTER_SERVICE": {"filter_life_pct"}, "WEAK_WIFI": {"wifi_rssi_dbm"}}.get(str(code), set()) <= readings.keys()
