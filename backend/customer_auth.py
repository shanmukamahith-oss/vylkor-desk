"""Google Identity sign-in, revocable sessions and private service profiles."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from google.auth import exceptions as google_errors
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.requests import HTTPConnection

from vylkor_mcp.phone_numbers import canonical_phone
from .field_data import role_for
from .geocoding import reverse_address
from .storage import Doc, FirestoreStore, MemoryStore, Store, now

SESSION = "__Host-vylkor-session"
CHALLENGE = "__Host-vylkor-signin"
WEEK = 7 * 24 * 3600
LOCAL_KEY = secrets.token_bytes(32)


def key() -> bytes:
    value = os.getenv("VYLKOR_SESSION_SIGNING_KEY", "").encode()
    if len(value) >= 32:
        return value
    if os.getenv("K_SERVICE") or os.getenv("VYLKOR_STORAGE") == "firestore":
        raise HTTPException(503, "Customer sign-in is temporarily unavailable.")
    return LOCAL_KEY


def mac(purpose: str, text: str) -> str:
    digest = hmac.digest(key(), f"{purpose}|{text}".encode(), "sha256")
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def signed(purpose: str, value: str, lifetime: int) -> str:
    content = value + "." + str(int(time.time()) + lifetime)
    return content + "." + mac(purpose, content)


def opened(purpose: str, cookie: str) -> str:
    if not cookie or len(cookie) > 256:
        return ""
    fields = cookie.split(".")
    if len(fields) != 3:
        return ""
    value, exp, tag = fields
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,90}", value) or not re.fullmatch(r"[0-9]{10}", exp):
        return ""
    if int(exp) <= time.time() or not hmac.compare_digest(mac(purpose, value + "." + exp).encode(), tag.encode()):
        return ""
    return value


def origin_allowed(conn: HTTPConnection) -> bool:
    origin = conn.headers.get("origin")
    if not origin:
        return bool(conn.scope["type"] == "http")
    canonical = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
    if canonical:
        return origin == canonical
    parts = urlsplit(origin)
    return not os.getenv("K_SERVICE") and parts.hostname in {"localhost", "127.0.0.1", "testserver"} and parts.netloc == conn.url.netloc


def set_cookie(response: Response, name: str, value: str, lifetime: int) -> None:
    response.set_cookie(name, value, httponly=True, secure=True, samesite="lax", path="/", max_age=lifetime)


def verify_csrf(req: Request) -> None:
    if not origin_allowed(req):
        raise HTTPException(403, "Request origin is unavailable.")
    sid = opened("session", req.cookies.get(SESSION, ""))
    challenge = opened("challenge", req.cookies.get(CHALLENGE, ""))
    # Signing in always uses the pre-login challenge, even if another tab recently logged in.
    binding = challenge if req.url.path == "/api/auth/google" else sid or challenge
    supplied = req.headers.get("X-CSRF-Token", "")
    if not binding or not supplied or not hmac.compare_digest(mac("csrf", binding).encode(), supplied.encode()):
        raise HTTPException(403, "Refresh the page and try again.")


async def read(store: Store, collection: str, doc_id: str) -> Doc:
    if isinstance(store, FirestoreStore):
        snap = await asyncio.to_thread(store.client.collection(collection).document(doc_id).get)
        return dict(snap.to_dict() or {}) if snap.exists else {}
    if isinstance(store, MemoryStore):
        return dict(store.resources.get((collection, doc_id), {}))
    raise HTTPException(503, "Customer storage is unavailable.")


async def save(store: Store, collection: str, doc_id: str, data: Doc, *, create: bool = False) -> None:
    if isinstance(store, FirestoreStore):
        from google.api_core.exceptions import AlreadyExists
        ref = store.client.collection(collection).document(doc_id)
        try:
            if create:
                await asyncio.to_thread(ref.create, data)
            else:
                await asyncio.to_thread(ref.set, data, merge=True)
        except AlreadyExists:
            raise HTTPException(401, "Sign-in expired. Refresh and sign in again.") from None
    elif isinstance(store, MemoryStore):
        k = (collection, doc_id)
        if create and k in store.resources:
            raise HTTPException(401, "Sign-in expired. Refresh and sign in again.")
        store.resources[k] = {**store.resources.get(k, {}), **data}
    else:
        raise HTTPException(503, "Customer storage is unavailable.")


def is_supervisor(identity: Doc) -> bool:
    configured = os.getenv("VYLKOR_SUPERVISOR_ACCOUNT", "").strip().casefold()
    return identity.get("role") in {"supervisor", "admin"} or bool(configured and identity.get("email", "").casefold() == configured)


async def identity_from_connection(conn: HTTPConnection, store: Store, *, refresh: bool = False) -> Doc:
    current = getattr(conn.state, "customer_identity", None)
    if isinstance(current, dict) and not refresh:
        return current
    sid = opened("session", conn.cookies.get(SESSION, ""))
    if sid:
        login = await read(store, "customer_sessions", hashlib.sha256(sid.encode()).hexdigest())
        if login and not login.get("revoked") and login.get("expires", 0) > time.time():
            identity = {k: login[k] for k in ("uid", "email", "name")}
            identity["role"] = await role_for(store, identity["email"])
            conn.state.customer_identity = identity
            return identity
    raise HTTPException(401, "Sign in with Google to continue.")


def verify_credential(credential: str, audience: str, nonce: str) -> Doc:
    from google.auth.transport.requests import Request as GoogleRequest
    from google.oauth2 import id_token

    try:
        claims = id_token.verify_oauth2_token(credential, GoogleRequest(), audience)  # type: ignore[no-untyped-call]
    except google_errors.TransportError:
        raise HTTPException(503, "Google sign-in is temporarily unavailable.") from None
    except (ValueError, google_errors.GoogleAuthError):
        raise HTTPException(401, "Google could not verify this sign-in.") from None
    sub, email = str(claims.get("sub", "")), str(claims.get("email", ""))
    if (claims.get("email_verified") is not True or not hmac.compare_digest(nonce.encode(), str(claims.get("nonce", "")).encode())
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sub) or not re.fullmatch(r"[^@\s<>]{1,100}@[^@\s<>]{1,150}", email)):
        raise HTTPException(401, "Google could not verify this account.")
    return {"uid": sub, "email": email, "name": str(claims.get("name") or email.split("@")[0])[:100]}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(Input):
    credential: str = Field(min_length=16, max_length=8192)
    nonce: str | None = Field(default=None, max_length=120)


class Address(Input):
    line1: str = Field(min_length=1, max_length=150)
    street: str = Field(min_length=1, max_length=150)
    landmark: str = Field(default="", max_length=120)
    city: str = Field(min_length=1, max_length=80)
    state: str = Field(min_length=1, max_length=80)
    pincode: str = Field(pattern=r"^[1-9][0-9]{5}$")


class Location(Input):
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)


class Profile(Input):
    @field_validator("phone", mode="before")
    @classmethod
    def normalize_phone(cls, value: object) -> str:
        return canonical_phone(value) if isinstance(value, str) else ""

    name: str = Field(min_length=1, max_length=100)
    phone: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    address: Address
    location: Location | None = None


def auth_router(store: Store) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/me")
    async def me(request: Request, response: Response) -> Doc:
        try:
            user: Doc | None = await identity_from_connection(request, store)
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
            user = None
        if user:
            profile = {k: v for k,v in (await read(store, "users", user["uid"])).items() if not k.startswith("_")}
            return {"user": {**user, "isSupervisor": is_supervisor(user)}, "isSupervisor": is_supervisor(user),
                    "profile": profile or None, "csrfToken": mac("csrf", opened("session", request.cookies[SESSION])),
                    "clientId": os.getenv("GOOGLE_IDENTITY_CLIENT_ID", ""), "nonce": ""}
        challenge = opened("challenge", request.cookies.get(CHALLENGE, ""))
        if not challenge:
            challenge = secrets.token_urlsafe(32)
            set_cookie(response, CHALLENGE, signed("challenge", challenge, 1200), 1200)
        return {"user": None, "isSupervisor": False, "profile": None, "clientId": os.getenv("GOOGLE_IDENTITY_CLIENT_ID", ""),
                "nonce": mac("google", challenge), "csrfToken": mac("csrf", challenge)}

    @router.post("/auth/google")
    async def login(body: Login, request: Request, response: Response) -> Doc:
        challenge = opened("challenge", request.cookies.get(CHALLENGE, ""))
        audience = os.getenv("GOOGLE_IDENTITY_CLIENT_ID", "")
        if not challenge:
            raise HTTPException(401, "Refresh the page to sign in.")
        if not audience:
            raise HTTPException(503, "Customer sign-in is not configured.")
        user = await asyncio.to_thread(verify_credential, body.credential, audience, mac("google", challenge))
        user["role"] = await role_for(store, user["email"])
        sid = mac("new-session", challenge)
        expires = int(time.time()) + WEEK
        await save(store, "customer_sessions", hashlib.sha256(sid.encode()).hexdigest(),
                   {**user, "expires": expires, "expiresAt": datetime.fromtimestamp(expires, UTC), "revoked": False}, create=True)
        set_cookie(response, SESSION, signed("session", sid, WEEK), WEEK)
        response.delete_cookie(CHALLENGE, path="/", secure=True, httponly=True, samesite="lax")
        return {"user": {**user, "isSupervisor": is_supervisor(user)}, "csrfToken": mac("csrf", sid)}

    @router.post("/auth/logout")
    async def logout(request: Request, response: Response) -> Doc:
        await identity_from_connection(request, store)
        sid = opened("session", request.cookies.get(SESSION, ""))
        await save(store, "customer_sessions", hashlib.sha256(sid.encode()).hexdigest(), {"revoked": True})
        for name in (SESSION, CHALLENGE):
            response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")
        return {"signedOut": True}

    @router.post("/profile/reverse-geocode")
    async def geocode(body: Location, request: Request) -> Doc:
        user = await identity_from_connection(request, store)
        return await reverse_address(store, user["uid"], body.lat, body.lng)

    @router.put("/profile")
    async def profile(body: Profile, request: Request) -> Doc:
        user = await identity_from_connection(request, store)
        record = {**body.model_dump(), "uid": user["uid"], "email": user["email"], "updatedAt": now()}
        await save(store, "users", user["uid"], record)
        return record

    @router.get("/me/tickets")
    async def history(request: Request) -> Doc:
        user = await identity_from_connection(request, store)
        rows = await store.read_customer_records(user["uid"])
        from .staff_updates import history as staff_history
        updates: dict[str, list[Doc]] = {}
        for update in await staff_history(store, user["uid"]):
            updates.setdefault(update["ticketId"], []).append(update)
        for row in rows:
            if row["kind"] == "ticket" and row.get("ticketId") in updates:
                row["staffUpdates"] = updates[row["ticketId"]]
        return {plural: [r for r in rows if r.get("kind") == singular][:100] for singular, plural in
                (("ticket", "tickets"), ("booking", "bookings"), ("escalation", "escalations"))}

    return router
