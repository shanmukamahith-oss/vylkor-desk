import httpx
import pytest
from fastapi import HTTPException

from backend import geocoding as geo
from backend.storage import MemoryStore


def test_google_address_uses_locality_and_does_not_guess_missing_house_numbers():
    parts = [("route", "Station Road"), ("sublocality_level_1", "Central"), ("locality", "Chennai"),
             ("administrative_area_level_1", "Tamil Nadu"), ("postal_code", "600001")]
    body = {"results": [{"addressComponents": [{"types": [k], "longText": v} for k, v in parts]}]}
    assert geo.google_fields(body) == {"street": "Station Road, Central", "city": "Chennai", "state": "Tamil Nadu",
                                       "pincode": "600001"}


async def test_fallback_rounds_coordinates_caches_area_and_limits_provider_across_accounts(monkeypatch):
    store = MemoryStore()
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.setattr(geo, "_area_cache", geo.OrderedDict())
    seen = []
    def respond(req):
        seen.append(req)
        return httpx.Response(200, json={"address": {"house_number": "7", "road": "Station Road", "town": "Chennai",
                                                       "state": "Tamil Nadu", "postcode": "600001"}})
    factory = geo.httpx.AsyncClient
    monkeypatch.setattr(geo.httpx, "AsyncClient", lambda **k: factory(transport=httpx.MockTransport(respond), **k))
    answer = await geo.reverse_address(store, "a", 13.01234, 80.12345)
    assert answer["source"] == "OpenStreetMap" and "line1" not in answer["address"]
    assert seen[0].url.params["lat"] == "13.012" and "VylkorDesk" in seen[0].headers["User-Agent"]
    assert await geo.reverse_address(store, "b", 13.01235, 80.12346) == answer and len(seen) == 1
    with pytest.raises(HTTPException) as limited:
        await geo.reverse_address(store, "c", 14.0, 81.0)
    assert limited.value.status_code == 429


async def test_lookup_outage_still_permits_manual_save(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.setenv("VYLKOR_NOMINATIM_URL", "")
    with pytest.raises(HTTPException) as failed:
        await geo.reverse_address(MemoryStore(), "a", 0, 0)
    assert failed.value.status_code == 503 and "Enter" in failed.value.detail
