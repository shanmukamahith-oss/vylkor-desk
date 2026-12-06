from collections import OrderedDict
from collections.abc import Iterable
import json

import httpx
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from .common import ToolError, fingerprint, slot_time
from .sandbox import run_fixture
from .schema import JSON, TOOLS

_VALIDATORS = {name: Draft202012Validator(spec["parameters"]) for name, spec in TOOLS.items()}


def validated(name: str, args: JSON, session_id: str) -> JSON:
    if name not in TOOLS:
        raise ToolError("Unknown tool.")
    if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128:
        raise ToolError("A valid session identifier is required.")
    errors = list(_VALIDATORS[name].iter_errors(args))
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
        clean_args["slot"] = slot_time(clean_args["slot"]).isoformat()
    return clean_args


class ToolHub:
    def __init__(self, live: bool = False, *, transport: httpx.AsyncBaseTransport | None = None,
                 sandbox_resets: Iterable[tuple[str, str]] = ()):
        self.live = live
        self.transport = transport
        self._reset_devices: OrderedDict[tuple[str, str], None] = OrderedDict.fromkeys(sandbox_resets)

    async def execute(self, name: str, args: JSON, session_id: str) -> JSON:
        clean_args = validated(name, args, session_id)
        if self.live:
            from .live import LiveTools
            async with httpx.AsyncClient(timeout=12, transport=self.transport, follow_redirects=False) as client:
                result = await LiveTools(client, session_id).execute(name, clean_args)
        else:
            device = (session_id, clean_args.get("appliance", ""))
            result = run_fixture(name, clean_args, session_id, reset=device in self._reset_devices)
            if name == "soft_reset_appliance":
                self._reset_devices[device] = None
                self._reset_devices.move_to_end(device)
                if len(self._reset_devices) > 2048:
                    self._reset_devices.popitem(last=False)
        return {**result, "mode": "live" if self.live else "sandbox", "provider": TOOLS[name]["provider"],
                "receiptId": fingerprint(session_id, name, clean_args)[:20]}


__all__ = ["TOOLS", "ToolError", "ToolHub", "validated"]
