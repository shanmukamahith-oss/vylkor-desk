"""Short-lived application credentials for calls to Google Cloud APIs."""
from __future__ import annotations

from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from google.auth.credentials import Credentials

_credentials: Credentials | None = None
_lock = Lock()


def adc_token() -> str:
    from google import auth
    from google.auth.transport.requests import Request

    global _credentials
    with _lock:
        if _credentials is None:
            _credentials, _ = auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not _credentials.valid:
            _credentials.refresh(Request())  # type: ignore[no-untyped-call]
        if not _credentials.token:
            raise ValueError("Application Default Credentials did not issue an access token.")
        return str(_credentials.token)
