from google.oauth2 import id_token
import pytest
from fastapi.testclient import TestClient

from backend import customer_auth as auth
from backend.main import create_app
from backend.storage import MemoryStore


CUSTOMER = {"sub": "12345678901", "name": "Service Customer", "email": "owner@example.net", "email_verified": True}
PROFILE = {"name": "Service Customer", "phone": "+12025550142",
           "address": {"line1": "Test residence", "street": "Test Street", "city": "Hyderabad", "state": "Telangana",
                       "pincode": "500001", "landmark": ""}, "location": {"lat": 17.39, "lng": 78.48}}


@pytest.fixture
def browser(monkeypatch):
    monkeypatch.setenv("GOOGLE_IDENTITY_CLIENT_ID", "customer-web-client")
    monkeypatch.setenv("VYLKOR_SESSION_SIGNING_KEY", "private-unit-test-key-for-cookie-signing-only")
    monkeypatch.setenv("GEMINI_API_KEY", "unit-test")
    store = MemoryStore()
    app = create_app(store)
    with TestClient(app, base_url="https://testserver") as client:
        yield store, client


def signin(browser, monkeypatch, claims=CUSTOMER):
    _, client = browser
    first = client.get("/api/me")
    data = first.json()
    assert data["user"] is None and client.cookies.get(auth.CHALLENGE)
    expected = data["nonce"]
    def google_verify(credential, transport, audience):
        assert credential == "verified-identity-credential" and audience == "customer-web-client"
        return {**claims, "nonce": expected}
    monkeypatch.setattr(id_token, "verify_oauth2_token", google_verify)
    response = client.post("/api/auth/google", json={"credential":"verified-identity-credential"},
                           headers={"X-CSRF-Token":data["csrfToken"], "Origin": "https://testserver"})
    assert response.status_code == 200, response.text
    cookie = response.headers.get_list("set-cookie")[0].lower()
    assert all(v in cookie for v in ["secure", "httponly", "samesite=lax", "path=/"])
    return {"X-CSRF-Token": client.get("/api/me").json()["csrfToken"]}


def test_customer_reverse_lookup_requires_login_and_preserves_profile(browser, monkeypatch):
    store, client = browser
    url = "/api/profile/reverse-geocode"
    challenge = client.get("/api/me").json()
    assert client.post(url, json=PROFILE["location"], headers={"X-CSRF-Token": challenge["csrfToken"]}).status_code == 401
    headers = signin(browser, monkeypatch)
    async def suggested(actual_store, uid, lat, lng):
        assert actual_store is store and uid == CUSTOMER["sub"]
        assert (lat, lng) == (17.39, 78.48)
        return {"source": "Google Maps", "address": {"city": "Hyderabad"}}
    monkeypatch.setattr(auth, "reverse_address", suggested)
    assert client.post(url, json={"lat": 91, "lng": 20}, headers=headers).status_code == 422
    assert client.post(url, json=PROFILE["location"], headers=headers).json()["address"]["city"] == "Hyderabad"
    assert client.get("/api/me").json()["profile"] is None


def test_verified_profile_cookie_history_and_revocation(browser, monkeypatch):
    store, client = browser
    assert client.get("/api/me/tickets").status_code == 401
    headers = signin(browser, monkeypatch)
    assert client.post("/api/sessions", json={}, headers=headers).status_code == 409
    assert client.put("/api/profile", json={**PROFILE, "email":"another@example.net"}, headers=headers).status_code == 422
    assert client.put("/api/profile", json={**PROFILE, "phone":"555"}, headers=headers).status_code == 422
    assert client.put("/api/profile", json=PROFILE, headers=headers).status_code == 200
    assert client.get("/api/me").json()["profile"]["email"] == CUSTOMER["email"]
    assert store.resources[("users", CUSTOMER["sub"])]["location"] == PROFILE["location"]
    assert client.get("/api/me/tickets").json() == {"tickets": [], "bookings": [], "escalations": []}
    created = client.post("/api/sessions", json={}, headers=headers)
    assert created.status_code == 201, created.text
    session = created.json()
    path = "/api/sessions/" + session["id"]
    assert client.get(path).status_code == 404
    access = {"X-Session-Token":session["accessToken"]}
    assert client.get(path,headers=access).status_code == 200
    saved = client.cookies.get(auth.SESSION)
    assert client.post("/api/auth/logout", json={}, headers=headers).status_code == 200
    client.cookies.set(auth.SESSION, saved)
    assert client.get(path, headers=access).status_code == 401
    assert not client.get("/api/me").json()["user"]


def test_login_nonce_replay_csrf_and_expiration(browser, monkeypatch):
    _, client = browser
    opening = client.get("/api/me").json()
    csrf = {"X-CSRF-Token":opening["csrfToken"]}
    payload = {"credential":"verified-identity-credential"}
    assert client.post("/api/auth/google", json=payload).status_code == 403
    assert client.post("/api/auth/google", json=payload, headers={**csrf,"Origin":"https://wrong.invalid"}).status_code == 403
    monkeypatch.setattr(id_token, "verify_oauth2_token", lambda *args: {**CUSTOMER, "nonce":"wrong"})
    assert client.post("/api/auth/google", json=payload, headers=csrf).status_code == 401
    challenge = client.cookies.get(auth.CHALLENGE)
    signin(browser, monkeypatch)
    client.cookies.clear()
    client.cookies.set(auth.CHALLENGE, challenge)
    assert client.post("/api/auth/google", json=payload, headers=csrf).status_code == 401
    expired = auth.signed("session", "a"*40, -1)
    assert not auth.opened("session", expired) and not auth.opened("challenge", expired)


def test_two_google_customers_cannot_share_calls(browser, monkeypatch):
    store, client = browser
    headers = signin(browser, monkeypatch)
    client.put("/api/profile", json=PROFILE, headers=headers).raise_for_status()
    first = client.post("/api/sessions", json={}, headers=headers).json()
    client.cookies.clear()
    signin(browser, monkeypatch, {**CUSTOMER,"sub":"12345678902","email":"other@example.net"})
    assert client.get("/api/me").json()["profile"] is None
    assert client.get("/api/sessions/"+first["id"], headers={"X-Session-Token":first["accessToken"]}).status_code == 404
    assert client.get("/api/supervisor/inbox").status_code == 403


def test_signed_in_customers_cannot_open_a_staff_voice_bridge(browser, monkeypatch):
    _, client = browser
    headers = signin(browser, monkeypatch)
    response = client.post("/api/me/escalations/ESC-000000000001/rejoin", json={}, headers=headers)
    assert response.status_code in (404, 405)
    assert client.get("/api/supervisor/inbox").status_code == 403
