import asyncio
import os
import re
import time
import weakref
from hashlib import sha256
from urllib.parse import quote

import httpx

from .common import ToolError, configured
from .schema import JSON


def path_id(value: str) -> str:
    return quote(value, safe="")


def resource_id(data: JSON, key: str) -> str:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip():
        raise ToolError(f"Provider response lacked {key}. Reconcile any submitted write before retrying.")
    return str(value)


def required_id(key: str) -> str:
    value = configured(key)
    if not re.fullmatch(r"[\w-]+", value, re.ASCII):
        raise ToolError(f"{key} must be a resource identifier.")
    return value


# Reuse the owner's short-lived grant across independent tools in one process.
# Locks follow their event loop; the cached value is bound to the exact credentials.
_token_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
_cached_grant: tuple[bytes, str, float] = (b"", "", 0.0)


class ProviderHTTPError(ToolError):
    def __init__(self, code: int):
        super().__init__(f"Provider returned HTTP {code}. Reconcile submitted writes before retrying.")
        self.status_code = code


class Gateway:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self._workspace_token: str | None = None

    async def request(self, method: str, url: str, *, headers: dict[str, str] | None = None,
                      body: JSON | None = None, params: dict[str, str] | None = None) -> JSON:
        try:
            response = await self.client.request(method, url, headers=headers, json=body, params=params)
        except httpx.RequestError as exc:
            raise ToolError("Provider transport failed. Reconcile submitted writes before retrying.") from exc
        if not 200 <= response.status_code < 300:
            raise ProviderHTTPError(response.status_code)
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError
            return data
        except ValueError as exc:
            raise ToolError("Provider returned an unreadable receipt. Reconcile submitted writes before retrying.") from exc

    async def workspace(self, method: str, url: str, *, body: JSON | None = None,
                        params: dict[str, str] | None = None) -> JSON:
        if not self._workspace_token:
            self._workspace_token = await self.workspace_token()
        return await self.request(method, url, headers={"Authorization": f"Bearer {self._workspace_token}"},
                                  body=body, params=params)

    async def workspace_token(self) -> str:
        direct = os.getenv("GOOGLE_WORKSPACE_ACCESS_TOKEN")
        if direct:
            return direct
        form = {key.lower(): configured("GOOGLE_WORKSPACE_" + key) for key in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN")}
        global _cached_grant
        digest = sha256("\x00".join(form.values()).encode()).digest()
        lock = _token_locks.setdefault(asyncio.get_running_loop(),asyncio.Lock())
        async with lock:
            key, existing, expiry = _cached_grant
            if digest == key and time.monotonic() < expiry:
                return existing
            try:
                response = await self.client.post("https://oauth2.googleapis.com/token", data={**form,"grant_type":"refresh_token"})
                response.raise_for_status()
                data = response.json()
                token = resource_id(data,"access_token")
                ttl = min(3600,max(0,int(data.get("expires_in",0))-60))
                _cached_grant = (digest,token,time.monotonic()+ttl)
                return token
            except (httpx.HTTPError, ValueError) as exc:
                raise ToolError("Workspace OAuth token refresh failed. Check the configured consent and credentials.") from exc

    async def vertex_token(self) -> str:
        if token := os.getenv("VERTEX_SEARCH_ACCESS_TOKEN"):
            return token
        def fetch() -> str:
            from google.auth import default
            from google.auth.transport.requests import Request
            credentials, _ = default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            credentials.refresh(Request())  # type: ignore[no-untyped-call]
            return str(credentials.token)
        try:
            return await asyncio.to_thread(fetch)
        except Exception as exc:
            raise ToolError("Vertex AI Search requires authorized Google Cloud credentials.") from exc
