"""Short-lived, session-bound dispatch offers shared by all Cloud Run instances."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import os
from typing import Any

import httpx

from vylkor_mcp.common import IST, SlotUnavailable, ToolError, fingerprint
from vylkor_mcp.live import LiveTools
from .phone_periods import requested_daypart
from .storage import Doc, Store

HOLD_MINUTES = 10


def schedule_key() -> str:
    return fingerprint(os.getenv("GOOGLE_CALENDAR_ID", "dispatch"), "calendar")[:24]


def working_slots(day: date, hours: Doc, moment: datetime) -> list[datetime]:
    start = datetime.combine(day, time.fromisoformat(hours["workingStart"]), IST)
    end = datetime.combine(day, time.fromisoformat(hours["workingEnd"]), IST)
    starts = []
    while start + timedelta(hours=1) <= end:
        if start > moment:
            starts.append(start)
        start += timedelta(hours=1)
    return starts


async def busy_intervals(sid: str, start: datetime, end: datetime) -> list[tuple[float, float]]:
    async with httpx.AsyncClient(timeout=12) as client:
        return await LiveTools(client, sid).dispatch_busy(start, end)


def active_rows(doc: Doc, now_ts: float) -> list[Doc]:
    return [r for r in doc.get("visits", []) if r["end"] > now_ts and r.get("holdUntil", r["end"]) > now_ts]


async def offer(store: Store, sid: str, day: date, hours: Doc, moment: datetime, *, request_text: str = "") -> Doc:
    period = requested_daypart(request_text)
    starts = [at for at in working_slots(day, hours, moment) if period.allows(at.hour)]
    external = await busy_intervals(sid, starts[0], starts[-1] + timedelta(hours=1)) if starts else []
    until = moment + timedelta(minutes=HOLD_MINUTES)
    def hold(doc: Doc) -> None:
        rows = active_rows(doc, moment.timestamp())
        # A new day's availability replaces this caller's temporary offers only.
        keep = [r for r in rows if r["sessionId"] != sid or "holdUntil" not in r]
        # A parallel booking can claim this session between the Calendar read and this
        # transaction. A confirmed or unsettled claim cannot authorize a second visit.
        if any(r["sessionId"] == sid for r in keep):
            doc["visits"] = keep
            return
        busy = external + [(r["start"], r["end"]) for r in keep]
        choices = [s for s in starts if not any(a < s.timestamp()+3600 and b > s.timestamp() for a, b in busy)]
        preferred = {10, 12, 15, 17, 19}
        choices.sort(key=lambda s: (s.hour not in preferred, s))
        keep.extend({"sessionId":sid, "start":s.timestamp(), "end":s.timestamp()+3600,
                     "holdUntil":until.timestamp()} for s in choices[:5])
        if len(keep) > 2000:
            raise ToolError("The dispatch schedule is full.")
        doc["visits"] = keep
    document = await store.resource("vylkor_dispatch_slots", schedule_key(), hold)
    held = sorted(datetime.fromtimestamp(r["start"], IST) for r in document["visits"]
                  if r["sessionId"] == sid and "holdUntil" in r)
    return {"date":day.isoformat(), "timezone":"Asia/Kolkata", "holdExpiresAt":until.isoformat(),
            **({"requestedPeriod":period.label} if period.label else {}),
            **({"reasonCode":"no_slots_in_requested_period"} if period.label and not held else {}),
            "slots":[{"slot":s.isoformat(), "localTime":s.strftime("%I:%M %p").lstrip("0")} for s in held]}


async def reserve(store: Store, sid: str, start: datetime, moment: datetime) -> None:
    low, high = start.timestamp(), start.timestamp() + 3600
    def claim(doc: dict[str, Any]) -> None:
        rows = active_rows(doc, moment.timestamp())
        if any(r["sessionId"] != sid and r["start"] < high and r["end"] > low for r in rows):
            raise SlotUnavailable("This appointment overlaps another specialist visit. Choose a different time.")
        keep = [r for r in rows if r["sessionId"] != sid or "holdUntil" not in r]
        original = next((r for r in keep if r["sessionId"] == sid), None)
        if original and original["start"] != low:
            raise ToolError("This call already reserved another appointment.")
        if not original:
            keep.append({"sessionId":sid, "start":low, "end":high})
        if len(keep) > 2000:
            raise ToolError("The dispatch schedule is full.")
        doc["visits"] = keep
    await store.resource("vylkor_dispatch_slots", schedule_key(), claim)


async def release_declined(store: Store, sid: str, start: datetime) -> None:
    def release(doc: Doc) -> None:
        doc["visits"] = [r for r in doc.get("visits", []) if not (
            r["sessionId"] == sid and r["start"] == start.timestamp() and "holdUntil" not in r)]
    await store.resource("vylkor_dispatch_slots", schedule_key(), release)
