"""Google Cloud Pub/Sub transport and authentication for push deliveries."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re

from fastapi import HTTPException, Request
from google.auth import exceptions
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.id_token import verify_oauth2_token
import httpx

from .cloud_auth import adc_token
from .storage import Doc


def project() -> str:
    value = os.getenv("GOOGLE_CLOUD_PROJECT", "")
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,61}[a-z0-9]", value):
        raise HTTPException(503, "Telemetry project unavailable.")
    return value


def resource(variable: str, default: str) -> str:
    value = os.getenv(variable, default)
    if not re.fullmatch(r"[A-Za-z][a-zA-Z0-9._~%-]{2,200}", value):
        raise HTTPException(503, "Telemetry routing unavailable.")
    return value


async def publish(event: Doc) -> str:
    topic = resource("VYLKOR_IOT_TOPIC", "vylkor-iot-telemetry")
    url = f"https://pubsub.googleapis.com/v1/projects/{project()}/topics/{topic}:publish"
    envelope = {k: event[k] for k in ("id", "deviceId", "sequence", "source", "receivedAt", "measuredAtMs", "bootId", "readings")}
    data = base64.b64encode(json.dumps(envelope, separators=(",", ":")).encode()).decode()
    try:
        token = await asyncio.to_thread(adc_token)
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.post(url, headers={"Authorization": "Bearer " + token},
                                         json={"messages": [{"data": data, "attributes": {"schema": "vylkor.iot.v3"}}]})
        response.raise_for_status()
        ids = response.json().get("messageIds", [])
        if len(ids) != 1 or not str(ids[0]).isdigit():
            raise ValueError("Invalid Pub/Sub acknowledgement")
        return str(ids[0])
    except (httpx.HTTPError, ValueError, exceptions.GoogleAuthError) as exc:
        raise HTTPException(503, "Telemetry stored. Retry the same event ID to confirm publication.") from exc


async def authorize_push(request: Request) -> None:
    audience = os.getenv("VYLKOR_IOT_PUSH_AUDIENCE", "")
    account = os.getenv("VYLKOR_IOT_PUSH_ACCOUNT", "")
    authorization = request.headers.get("authorization", "")
    if not account or not audience:
        raise HTTPException(503, "Telemetry subscriber is unconfigured.")
    if not authorization.startswith("Bearer ") or len(authorization) > 8192:
        raise HTTPException(401, "Subscriber authentication required.")
    # Distinguish a cert service outage from a token that Google rejected.
    try:
        claims = await asyncio.to_thread(verify_oauth2_token, authorization[7:], GoogleRequest(), audience)
    except exceptions.TransportError:
        raise HTTPException(503, "Google key verification temporarily unavailable.") from None
    except (ValueError, exceptions.GoogleAuthError):
        raise HTTPException(401, "Subscriber identity unavailable.") from None
    if claims.get("email") != account or claims.get("email_verified") is not True:
        raise HTTPException(403, "Subscriber identity differs.")


def unpack(body: Doc) -> tuple[str, str, str]:
    name = resource("VYLKOR_IOT_SUBSCRIPTION", "vylkor-iot-telemetry-push")
    if body.get("subscription") != f"projects/{project()}/subscriptions/{name}":
        raise HTTPException(403, "Unexpected telemetry subscription.")
    try:
        message = body["message"]
        if len(message["data"]) > 12000:
            raise ValueError
        data = json.loads(base64.b64decode(message["data"], validate=True))
        did, eid, mid = data["deviceId"], data["id"], message["messageId"]
        if not (re.fullmatch(r"IOT-[0-9a-f]{32}", did) and re.fullmatch(r"[A-Za-z0-9_-]{8,120}", eid)
                and re.fullmatch(r"[0-9]{1,40}", mid)):
            raise ValueError
        return did, eid, mid
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise HTTPException(400, "Invalid telemetry message.") from None
