from __future__ import annotations

import json
from functools import cache
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from .common import ToolError, fingerprint, slot_time
from .schema import JSON, TOOLS
from .categories import APPLIANCE_ALIASES
from .appointment_time import visit_slot

@cache
def _validator(name: str) -> Draft202012Validator:
    from jsonschema import Draft202012Validator
    return Draft202012Validator(TOOLS[name]["parameters"])


def validated(name: str, args: JSON, session_id: str) -> JSON:
    if name not in TOOLS:
        raise ToolError("Unknown tool.")
    if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128:
        raise ToolError("A valid session identifier is required.")
    args = args.copy()
    if isinstance(args.get("appliance"), str):
        label = " ".join(args["appliance"].split()).casefold()
        args["appliance"] = APPLIANCE_ALIASES.get(label, args["appliance"])
    errors = list(_validator(name).iter_errors(args))
    if errors:
        issue = errors[0]
        field = ".".join(str(key) for key in issue.absolute_path) or "arguments"
        raise ToolError(f"Invalid {name} {field} ({issue.validator}).")
    try:
        json.dumps(args, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ToolError("Tool arguments must contain finite JSON values.") from exc
    clean_args = args.copy()
    if "slot" in clean_args:
        clean_args["slot"] = visit_slot(clean_args["slot"]) or slot_time(clean_args["slot"]).isoformat()
    return clean_args


class ToolHub:
    def __init__(self, live: bool = True, *, transport: httpx.AsyncBaseTransport | None = None, context: JSON | None = None):
        if not live:
            raise ToolError("Live providers are required.")
        self.transport = transport
        self.context = context or {}

    async def execute(self, name: str, args: JSON, session_id: str) -> JSON:
        from .live import LiveTools
        clean_args = validated(name, args, session_id)
        async with httpx.AsyncClient(timeout=12, transport=self.transport, follow_redirects=False) as client:
            result = await LiveTools(client, session_id, self.context).execute(name, clean_args)
        return {**result, "mode": "live", "provider": TOOLS[name]["provider"],
                "receiptId": fingerprint(session_id, name, clean_args)[:20]}


__all__ = ["TOOLS", "ToolError", "ToolHub", "validated"]
