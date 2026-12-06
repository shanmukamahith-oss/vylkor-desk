from datetime import datetime, time, timedelta
from hashlib import sha256
import json
import os
from zoneinfo import ZoneInfo

from .schema import JSON

IST = ZoneInfo("Asia/Kolkata")


class ToolError(ValueError):
    """A validation or provider failure safe to show in the execution log."""


def configured(key: str) -> str:
    value = os.getenv(key, "").strip()
    if not value:
        raise ToolError(f"Live connector requires {key}.")
    return value


def fingerprint(session: str, name: str, args: JSON | None = None) -> str:
    encoded = json.dumps([session, name, args or {}], sort_keys=True, ensure_ascii=False)
    return sha256(encoded.encode()).hexdigest()


def public_ref(session: str) -> str:
    return "VD-" + fingerprint(session, "public-proof")[:12].upper()


def slot_time(value: str | None = None) -> datetime:
    if value is None:
        tomorrow = datetime.now(IST).date() + timedelta(days=1)
        return datetime.combine(tomorrow, time(10), IST)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError
        return parsed.astimezone(IST).replace(microsecond=0)
    except ValueError as exc:
        raise ToolError("The slot must be an ISO 8601 date/time with an explicit UTC offset.") from exc


def slides_from_metrics(metrics: JSON) -> JSON:
    calls, completed = metrics["calls"], metrics["completed"]
    if completed > calls:
        raise ToolError("Completed calls cannot exceed the call count.")
    fix, latency = metrics.get("firstContactFixPct"), metrics.get("avgLatencyMs")
    return {
        "title": "Vylkor Desk — Weekly Operations Report",
        "slides": [
            {"title": "Vylkor Desk — Weekly Operations Report", "bullets": [
                "Team Genz Innovators · Live GCP & Workspace Telemetry · Last updated " +
                datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")]},
            {"title": "Service volume", "bullets": [f"Sessions in this reporting scope: {calls}",
                                                    f"Completed sessions: {completed}"]},
            {"title": "Service quality", "bullets": [
                "First-contact fix: no observed resolutions" if fix is None else f"First-contact fix: {fix:g}%",
                "Voice latency: no native audio samples" if latency is None else f"Average first-byte voice latency: {latency:g} ms"]},
            {"title": "Cost assumptions", "bullets": ["Illustrative cost per AI call: ₹15",
                "Illustrative cost per human call: ₹95", "Modeled reduction: 84.2%"]},
        ],
    }
