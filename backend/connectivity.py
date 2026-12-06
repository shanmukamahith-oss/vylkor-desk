"""Read-only provider checks and the shared daily public voice allowance."""
import asyncio
import os
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from google.cloud import firestore

from vylkor_mcp.http import Gateway
from .storage import Doc, FirestoreStore, Store, now
from .voice import voice_configured

LABELS = {"calendar": "Calendar", "sheets": "Sheets", "gmail": "Gmail", "drive": "Drive",
          "docs": "Docs", "slides": "Slides", "firestore": "Firestore", "home": "Appliance telemetry",
          "ticketing": "Ticketing", "zendesk": "Zendesk"}
WORKSPACE_SECRETS = ("GOOGLE_WORKSPACE_CLIENT_ID", "GOOGLE_WORKSPACE_CLIENT_SECRET", "GOOGLE_WORKSPACE_REFRESH_TOKEN")


def judge_enabled(store: Store) -> bool:
    return os.getenv("VYLKOR_PUBLIC_JUDGE") == "1" and store.name == "firestore" and voice_configured()


async def reserve_judge_call(store: Store) -> None:
    if not isinstance(store, FirestoreStore):
        raise HTTPException(503, "Durable judge quota unavailable.")
    limit = max(0, min(100, int(os.getenv("VYLKOR_JUDGE_DAILY_LIMIT", "24"))))
    day = datetime.now(UTC).date().isoformat()
    ref = store.client.collection("vylkor_judge_usage").document(day)
    def reserve(transaction: Any) -> None:
        snap = ref.get(transaction=transaction)
        used = int((snap.to_dict() or {}).get("started", 0))
        if used >= limit:
            raise HTTPException(429, "The public voice allowance for today has been used. It renews at 00:00 UTC.")
        transaction.set(ref, {"day": day, "started": used + 1})
    await asyncio.to_thread(firestore.transactional(reserve), store.client.transaction())


class ConnectorStatus:
    def __init__(self, store: Store):
        self.store = store
        self.lock = asyncio.Lock()
        self.checked = -1e6
        self.last: Doc = {}

    async def report(self) -> Doc:
        async with self.lock:
            if self.last and time.monotonic() - self.checked < 60:
                return self.last
            self.last = await self.read()
            self.checked = time.monotonic()
            return self.last

    async def read(self) -> Doc:
        rows = {key: {"id": key, "label": label, "status": "unavailable", "detail": "Live provider is not configured."}
                for key, label in LABELS.items()}
        def set_status(key: str, status: str, detail: str, stamp: str = "") -> None:
            rows[key].update(status=status, detail=detail)
            if stamp:
                rows[key]["verifiedAt"] = stamp
        proofs: Doc = {}
        live = os.getenv("VYLKOR_CONNECTORS") == "live"
        if isinstance(self.store, FirestoreStore):
            try:
                proofs = await self.store.provider_proofs()
                set_status("firestore", "verified", "Read the provider receipt collection.", now())
            except Exception:
                set_status("firestore", "unavailable", "Firestore readback failed.")
        if live and rows["firestore"]["status"] == "verified":
            for key, description in (("home","LIVE GCP FIRESTORE · demo device state"), ("ticketing","LIVE GCP FIRESTORE · service tickets")):
                proof = proofs.get(key)
                set_status(key, "verified" if proof else "configured", description, proof.get("timestamp", "") if proof else "")
        set_status("zendesk", "unavailable", "Firestore handles service tickets and escalations.")
        links: dict[str, str] = {}
        resources = {
            "calendar": ("GOOGLE_CALENDAR_ID", "https://www.googleapis.com/calendar/v3/calendars/", "id", ""),
            "drive": ("GOOGLE_DRIVE_SOP_FOLDER_ID", "https://www.googleapis.com/drive/v3/files/", "id", ""),
            "docs": ("GOOGLE_PROOF_DOC_ID", "https://docs.googleapis.com/v1/documents/", "documentId", "document"),
            "sheets": ("GOOGLE_SHEET_ID", "https://sheets.googleapis.com/v4/spreadsheets/", "spreadsheetId", "spreadsheets"),
            "slides": ("GOOGLE_SLIDES_ID", "https://slides.googleapis.com/v1/presentations/", "presentationId", "presentation"),
        }
        if live and all(os.getenv(k) for k in WORKSPACE_SECRETS):
            async with httpx.AsyncClient(timeout=6) as http:
                try:
                    token = await Gateway(http).workspace_token()
                except Exception:
                    token = ""
                async def probe(key: str, spec: tuple[str, str, str, str]) -> None:
                    env, base, field, link_type = spec
                    rid = os.getenv(env, "")
                    if not rid or not token:
                        return
                    try:
                        result = await http.get(base + quote(rid, safe=""), params={"fields": field},
                                                headers={"Authorization": "Bearer " + token})
                        if result.is_success and result.json().get(field) == rid:
                            set_status(key, "verified", "Read the dedicated demo resource.", now())
                            if link_type:
                                label = {"sheets": "sheet", "docs": "doc", "slides": "slides"}[key]
                                links[label] = f"https://docs.google.com/{link_type}/d/{rid}/edit"
                        else:
                            set_status(key, "unavailable", f"Resource read returned HTTP {result.status_code}.")
                    except (httpx.RequestError, ValueError):
                        set_status(key, "unavailable", "Resource readback failed.")
                await asyncio.gather(*(probe(key, spec) for key, spec in resources.items()))
                folder = os.getenv("GOOGLE_PROOF_FOLDER_ID")
                if rows["drive"]["status"] == "verified" and folder:
                    links["folder"] = "https://drive.google.com/drive/folders/" + quote(folder, safe="")
                if token and os.getenv("GOOGLE_RECEIPT_TO"):
                    proof = proofs.get("gmail")
                    set_status("gmail", "verified" if proof else "configured",
                               "Gmail accepted a live message." if proof else "Awaiting first Gmail send receipt.",
                               proof.get("timestamp", "") if proof else "")
        return {"connectors": list(rows.values()), "proofLinks": links, "judgeLive": judge_enabled(self.store)}
