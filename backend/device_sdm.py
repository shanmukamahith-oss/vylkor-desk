"""Read only the Google SDM device explicitly bound to an authenticated owner."""
import json
import os
import re
from urllib.parse import quote

import httpx

from vylkor_mcp.common import ToolError
from .storage import Doc, now

SDM = "https://smartdevicemanagement.googleapis.com/v1"
TRAITS = {
    "Temperature": ("ambientTemperatureCelsius", "ambientC"),
    "Humidity": ("ambientHumidityPercent", "humidityPct"),
    "ThermostatHvac": ("status", "hvacStatus"),
    "Connectivity": ("status", "connectivity"),
}


def binding(owner: str, appliance: str) -> str:
    try:
        device = json.loads(os.getenv("SDM_DEVICE_MAP", "{}")).get(owner, {}).get(appliance, "")
        if isinstance(device, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,512}", device):
            return device
    except (AttributeError, ValueError):
        raise ToolError("The SDM device mapping needs operator attention.") from None
    return ""


async def read_nest(device: str, appliance: str) -> Doc:
    keys = ("SDM_PROJECT_ID", "SDM_CLIENT_ID", "SDM_CLIENT_SECRET", "SDM_REFRESH_TOKEN")
    project, client_id, secret, refresh = (os.getenv(k, "").strip() for k in keys)
    if not all((project, client_id, secret, refresh)):
        raise ToolError("The linked Google SDM account needs authorization.")
    path = f"enterprises/{quote(project, safe='')}/devices/{quote(device, safe='')}"
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=False) as client:
            token = await client.post("https://oauth2.googleapis.com/token", data={
                "grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id, "client_secret": secret,
            })
            access = token.raise_for_status().json()["access_token"]
            res = await client.get(f"{SDM}/{path}", headers={"Authorization": "Bearer " + access})
            payload = res.raise_for_status().json()
            if payload.get("name") != path:
                raise ToolError("Google SDM did not return the linked device.")
            traits = payload["traits"]
            readings = {label: traits["sdm.devices.traits." + trait][field] for trait, (field, label) in TRAITS.items()
                        if field in traits.get("sdm.devices.traits." + trait, {})}
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        raise ToolError("Google SDM could not verify a reading for the linked device.") from exc
    if not readings or readings.get("connectivity") == "OFFLINE":
        raise ToolError("The linked Nest device has no available online telemetry.")
    names = ", ".join(f"{k} {v}" for k, v in readings.items())
    return {"deviceId": device, "appliance": appliance, "sensorReadings": readings, "sourceMode": "LIVE GOOGLE SDM",
            "provider": "Google SDM", "checkedAt": now(), "confirmation": f"Google SDM reports {names}."}
