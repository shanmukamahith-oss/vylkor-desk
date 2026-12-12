"""Reverse lookup initiated by a signed-in customer editing their service address."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
from collections import OrderedDict
from typing import Any

import httpx
from fastapi import HTTPException
from google.auth.exceptions import GoogleAuthError

from .storage import Doc, Store

SCOPE = "https://www.googleapis.com/auth/maps-platform.geocode.location"
OSM_URL = "https://nominatim.openstreetmap.org/reverse"
_area_cache: OrderedDict[tuple[float, float], tuple[float, dict[str, str]]] = OrderedDict()


def google_fields(body: Doc) -> dict[str, str]:
    parts: dict[str, str] = {}
    for result in body.get("results") or []:
        for part in result.get("addressComponents") or []:
            for kind in part.get("types") or []:
                if part.get("longText"):
                    parts.setdefault(kind, part["longText"])
    street = [parts.get(k, "") for k in ("route", "sublocality_level_2", "sublocality_level_1")]
    return fields(parts.get("street_number", ""), ", ".join(dict.fromkeys(filter(None, street))),
                  parts.get("locality") or parts.get("postal_town") or parts.get("administrative_area_level_3", ""),
                  parts.get("administrative_area_level_1", ""), parts.get("postal_code", ""))


def fields(house: str, street: str, city: str, state: str, pin: str) -> dict[str, str]:
    data = {"line1": house[:150], "street": street[:150], "city": city[:80], "state": state[:80],
            "pincode": pin if re.fullmatch(r"[1-9]\d{5}", pin) else ""}
    return {k: v.strip() for k, v in data.items() if v.strip()}


def osm_fields(body: Doc) -> dict[str, str]:
    parts = body.get("address") or {}
    street = parts.get("road") or parts.get("pedestrian") or parts.get("residential") or ""
    locality = parts.get("neighbourhood") or parts.get("suburb") or parts.get("quarter") or ""
    # The fallback uses an approximate pin. A nearby building's number is not the customer's.
    return fields("", ", ".join(dict.fromkeys(filter(None, (street, locality)))),
                  parts.get("city") or parts.get("town") or parts.get("village") or parts.get("municipality") or "",
                  parts.get("state") or "", parts.get("postcode") or "")


def google_lookup(lat: float, lng: float, project: str) -> dict[str, str]:
    import google.auth
    from google.auth.transport.requests import Request

    credentials, _ = google.auth.default(scopes=[SCOPE])
    credentials.refresh(Request())  # type: ignore[no-untyped-call]
    response = httpx.get(f"https://geocode.googleapis.com/v4/geocode/location/{lat:.6f},{lng:.6f}",
                         params={"languageCode": "en"},
                         headers={"Authorization": f"Bearer {credentials.token}", "X-Goog-User-Project": project,
                                  "X-Goog-FieldMask": "results.addressComponents"}, timeout=4)
    response.raise_for_status()
    return google_fields(response.json())


async def reserve(store: Store, key: str, interval: float) -> None:
    def claim(row: Doc) -> None:
        current = time.time()
        if current < row.get("next", 0):
            raise HTTPException(429, "Address lookup is busy. Try again shortly or enter your address.")
        row["next"] = current + interval
    await store.resource("vylkor_geocode_limits", key, claim)


async def reverse_address(store: Store, uid: str, lat: float, lng: float) -> dict[str, Any]:
    await reserve(store, "customer-" + hashlib.sha256(uid.encode()).hexdigest(), 4)
    if project := os.getenv("GOOGLE_CLOUD_PROJECT"):
        try:
            address = await asyncio.wait_for(asyncio.to_thread(google_lookup, lat, lng, project), timeout=7)
            if address:
                return {"address": address, "source": "Google Maps"}
        except (httpx.HTTPError, GoogleAuthError, TimeoutError, ValueError):
            pass
    url = os.environ.get("VYLKOR_NOMINATIM_URL", OSM_URL)
    point = (round(lat, 3), round(lng, 3))
    cached = _area_cache.get(point)
    if cached and cached[0] > time.monotonic():
        return {"address": cached[1], "source": "OpenStreetMap"}
    if url:
        await reserve(store, "nominatim", 1.25)
        try:
            origin = os.getenv("PUBLIC_BASE_URL") or "https://github.com/shanmukamahith-oss/vylkor-desk"
            async with httpx.AsyncClient(timeout=4) as client:
                response = await client.get(url, params={"format": "jsonv2", "lat": point[0], "lon": point[1],
                                            "addressdetails": 1, "accept-language": "en"},
                                            headers={"User-Agent": f"VylkorDesk/2.2 (+{origin})"})
            response.raise_for_status()
            address = osm_fields(response.json())
            if address:
                _area_cache[point] = (time.monotonic() + 3600, address)
                _area_cache.move_to_end(point)
                if len(_area_cache) > 256:
                    _area_cache.popitem(last=False)
                return {"address": address, "source": "OpenStreetMap"}
        except (httpx.HTTPError, ValueError):
            pass
    raise HTTPException(503, "Your pin is ready. Address lookup is unavailable. Enter the service address below.")
