"""Application credentials for calls to Google Cloud APIs."""
import google.auth
from google.auth.transport.requests import Request


def adc_token() -> str:
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials.refresh(Request())  # type: ignore[no-untyped-call]
    if not credentials.token:
        raise ValueError("Application Default Credentials did not issue an access token.")
    return str(credentials.token)
