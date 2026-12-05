"""One-shot, operator-only export of content-free weekly session aggregates."""
from __future__ import annotations

import argparse
import asyncio
import base64
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import json
import os
import re
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import google.auth
from google.auth.transport.requests import Request
import httpx
from dotenv import load_dotenv

from .storage import FIELDS, FirestoreStore

Json = dict[str, Any]
BYTE_CAP = 10 * 1024 * 1024
FIXTURE = dict(calls=12, completed=8, knownOutcomes=6, fixed=3, latencySum=0, latencyCount=0)


def identifier(key: str, pattern: str) -> str:
    value = os.getenv(key, "")
    if not re.fullmatch(pattern, value, flags=re.ASCII):
        raise ValueError(f"Configure a valid {key}.")
    return value


def aggregate(values: Json) -> dict[str, int]:
    """Only this exact allowlist of nonnegative counters can enter a message."""
    result: dict[str, int] = {}
    for field in FIELDS:
        value = values[field]
        if type(value) is not int or value < 0:
            raise ValueError(f"Invalid {field} counter.")
        result[field] = value
    if (result["completed"] > result["calls"] or result["fixed"] > result["knownOutcomes"]
            or result["knownOutcomes"] > result["calls"] or (not result["latencyCount"] and result["latencySum"])):
        raise ValueError("Inconsistent session counters.")
    return result


def adc_token() -> str:
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials.refresh(Request())  # type: ignore[no-untyped-call]
    if not credentials.token:
        raise ValueError("Application Default Credentials did not issue an access token.")
    return str(credentials.token)


async def weekly_query(client: httpx.AsyncClient, project: str, headers: dict[str, str], day: date,
                       mode: str) -> tuple[dict[str, int], Json]:
    table = identifier("VYLKOR_BIGQUERY_TABLE", r"[A-Za-z_]\w{0,127}\.[A-Za-z_]\w{0,127}")
    location = identifier("VYLKOR_BIGQUERY_LOCATION", r"[A-Za-z][A-Za-z0-9-]{0,40}")
    sums = ", ".join(f"COALESCE(SUM({field}), 0) AS {field}" for field in FIELDS)
    sql = (f"SELECT {sums} FROM `{project}.{table}` WHERE day BETWEEN DATE_SUB(@endDay, INTERVAL 6 DAY) "
           "AND @endDay AND mode = @mode")
    params = [{"name": key, "parameterType": {"type": kind}, "parameterValue": {"value": value}} for
              key, kind, value in [("endDay", "DATE", day.isoformat()), ("mode", "STRING", mode)]]
    url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{project}/queries"
    response = await client.post(url, headers=headers, json={"query": sql, "parameterMode": "NAMED",
        "queryParameters": params, "useLegacySql": False, "useQueryCache": True, "location": location,
        "maximumBytesBilled": str(BYTE_CAP), "maxResults": 1, "timeoutMs": 5000,
        "jobTimeoutMs": "20000", "requestId": str(uuid4())})
    response.raise_for_status()
    data = response.json()
    job_id = data.get("jobReference", {}).get("jobId")
    if data.get("jobComplete") is False and isinstance(job_id, str) and re.fullmatch(r"[\w-]{1,256}", job_id):
        response = await client.get(f"{url}/{job_id}", headers=headers,
                                    params={"location": location, "timeoutMs": "10000", "maxResults": "1"})
        response.raise_for_status()
        data = response.json()
    if data.get("jobComplete") is not True:
        raise ValueError(f"BigQuery job {job_id or '(unknown)'} is incomplete. Check the job before rerunning.")
    fields = data.get("schema", {}).get("fields", [])
    rows = data.get("rows", [])
    if ([f.get("name") for f in fields] != list(FIELDS) or len(rows) != 1
            or len(rows[0].get("f", [])) != len(FIELDS) or str(data.get("totalRows")) != "1"
            or any(f.get("type") not in {"INT64", "INTEGER"} for f in fields)):
        raise ValueError("BigQuery returned an unexpected aggregate schema or row count.")
    counts = aggregate({key: int(cell["v"]) for key, cell in zip(FIELDS, rows[0]["f"], strict=True)})
    return counts, {"jobId": job_id, "maximumBytesBilled": BYTE_CAP, "table": f"{project}.{table}",
                    "totalBytesProcessed": data.get("totalBytesProcessed"), "totalBytesBilled": data.get("totalBytesBilled")}


async def export(client: httpx.AsyncClient, *, day: date, source: str = "fixture", mode: str = "sandbox",
                 publish: bool = False, token: str | None = None) -> Json:
    if source not in {"fixture", "bigquery", "firestore"} or mode not in {"sandbox", "live"}:
        raise ValueError("Invalid export source or call mode.")
    if source == "fixture" and mode != "sandbox":
        raise ValueError("Fixture exports require sandbox call mode.")
    project = identifier("GOOGLE_CLOUD_PROJECT", r"[a-z][a-z0-9-]{4,28}[a-z0-9]") if source != "fixture" or publish else ""
    topic = identifier("VYLKOR_PUBSUB_TOPIC", r"[A-Za-z][A-Za-z0-9._~+%-]{2,254}") if publish else ""
    headers: dict[str, str] = {}
    if source == "bigquery" or publish:
        if token is None:
            token = await asyncio.to_thread(adc_token)
        headers["Authorization"] = f"Bearer {token}"
    counts = aggregate(FIXTURE)
    query: Json | None = None
    if source == "bigquery":
        counts, query = await weekly_query(client, project, headers, day, mode)
    elif source == "firestore":
        if day != datetime.now(UTC).date():
            raise ValueError("Firestore totals cover the current seven UTC calendar dates.")
        stored = await FirestoreStore().totals(mode)
        counts = aggregate({field: stored.get(field, 0) for field in FIELDS})
    event = {"type": "vylkor.weekly-operations.v1", "source": "synthetic-fixture" if source == "fixture" else source,
             "callMode": mode, "fromUtc": (day - timedelta(days=6)).isoformat(), "throughUtc": day.isoformat(),
             "totals": counts}
    encoded = json.dumps(event, separators=(",", ":"), sort_keys=True).encode()
    event_key = sha256(encoded).hexdigest()
    receipt: Json = {"mode": "sandbox", "eventKey": event_key}
    if publish:
        resource = f"projects/{project}/topics/{topic}"
        message = {"data": base64.b64encode(encoded).decode(), "attributes": {"eventKey": event_key}}
        try:
            response = await client.post(f"https://pubsub.googleapis.com/v1/projects/{project}/topics/{quote(topic, safe='')}:publish",
                                         headers=headers, json={"messages": [message]})
            response.raise_for_status()
            ids = response.json().get("messageIds")
            if not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str) or not ids[0]:
                raise ValueError("Missing Pub/Sub message ID.")
        except httpx.HTTPStatusError as exc:
            if 400 <= exc.response.status_code < 500 and exc.response.status_code != 408:
                raise ValueError(f"Pub/Sub rejected the publish with HTTP {exc.response.status_code}.") from exc
            raise ValueError(f"Pub/Sub acceptance is unknown. Reconcile event {event_key} before retrying.") from exc
        except (httpx.RequestError, ValueError) as exc:
            raise ValueError(f"Pub/Sub acceptance is unknown. Reconcile event {event_key} before retrying.") from exc
        receipt.update(mode="live", topic=resource, messageId=ids[0])
    return {"event": event, "query": query, "publish": receipt}


async def main() -> None:
    load_dotenv(".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=["fixture", "firestore", "bigquery"], default="fixture")
    parser.add_argument("--call-mode", choices=["sandbox", "live"], default="sandbox")
    parser.add_argument("--through", type=date.fromisoformat, default=datetime.now(UTC).date(), metavar="YYYY-MM-DD")
    parser.add_argument("--publish", action="store_true", help="Submit one aggregate to the existing Pub/Sub topic")
    args = parser.parse_args()
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        try:
            result = await export(client, day=args.through, source=args.source, mode=args.call_mode, publish=args.publish)
        except (ValueError, httpx.HTTPError, google.auth.exceptions.GoogleAuthError) as exc:
            parser.exit(1, f"Analytics export failed. {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
