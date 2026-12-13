"""Read-only provider checks and the daily customer call allowance."""
import asyncio
import os
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from vylkor_mcp.http import Gateway
from vylkor_mcp.common import ToolError
from vylkor_mcp.zendesk import Zendesk, ZendeskAccessUnavailable, enabled as zendesk_enabled
from .storage import Doc, FirestoreStore, Store, now

LABELS = {"calendar": "Calendar", "sheets": "Sheets", "gmail": "Gmail", "drive": "Drive",
          "docs": "Docs", "slides": "Slides", "firestore": "Firestore",
          "ticketing": "Ticketing", "zendesk": "Zendesk", "telemetry": "Connected appliance telemetry"}
WORKSPACE_SECRETS = ("GOOGLE_WORKSPACE_CLIENT_ID", "GOOGLE_WORKSPACE_CLIENT_SECRET", "GOOGLE_WORKSPACE_REFRESH_TOKEN")


async def reserve_customer_call(store: Store, session_id: str = "", *, check_only: bool = False, lease: str = "", deadline: float = 0) -> bool:
    """Reserve once and return whether the same session already held an admission."""
    if not isinstance(store, FirestoreStore):
        if os.getenv("K_SERVICE"):
            raise HTTPException(503, "Customer call storage is temporarily unavailable.")
        if session_id:
            doc = await store.get(session_id)
            from .callbacks import connected_for_session
            await connected_for_session(store, doc)
            await store.update(session_id, lambda row: row.update(_voiceConnected=True, _voiceDeadline=row.get("_voiceDeadline") or deadline))
            return bool(doc.get("_voiceConnected"))
        return False
    from google.cloud import firestore
    limit = max(0, min(24, int(os.getenv("VYLKOR_CALLS_PER_DAY", "24"))))
    day = datetime.now(UTC).date().isoformat()
    ref = store.client.collection("vylkor_customer_usage").document(day)
    def reserve(transaction: Any) -> bool:
        session = store.sessions.document(session_id) if session_id else None
        state = (session.get(transaction=transaction).to_dict() or {}) if session is not None else {}
        if session is not None and lease and state.get("_voiceClaim") != lease:
            raise HTTPException(409, "The voice connection changed during admission.")
        callback = None
        if appointment_id := (state.get("_scheduledCallback") or {}).get("id"):
            from .callbacks import mark_web_connected
            from .field_data import CALLBACKS
            callback = store.client.collection(CALLBACKS).document(appointment_id)
            appointment = callback.get(transaction=transaction).to_dict() or {}
            mark_web_connected(appointment, state)
        if not state.get("_voiceAdmittedOn"):
            snap = ref.get(transaction=transaction)
            used = int((snap.to_dict() or {}).get("started", 0))
            if used >= limit:
                raise HTTPException(429, "The service call allowance for today has been used. It renews at 00:00 UTC.")
            if not check_only:
                transaction.set(ref, {"day": day, "started": used + 1}, merge=True)
        if session is not None and not check_only:
            transaction.update(session, {"_voiceAdmittedOn": state.get("_voiceAdmittedOn") or day,
                                         "_voiceConnected": True, "_voiceDeadline": state.get("_voiceDeadline") or deadline})
            if callback is not None:
                transaction.update(callback, {"status": "answered", "updatedAt": appointment["updatedAt"]})
        return bool(state.get("_voiceAdmittedOn") or state.get("_voiceConnected"))
    return bool(await asyncio.to_thread(firestore.transactional(reserve), store.client.transaction()))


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
            device = proofs.get("telemetry") or {}
            if device.get("sourceMode") in {"LIVE CONNECTED TELEMETRY NODE", "LIVE GOOGLE SDM"}:
                set_status("telemetry", "verified", "Last verified reading from " + device["sourceMode"] + ".", device["timestamp"])
            else:
                set_status("telemetry", "configured", "Owners can connect a telemetry publisher at /device-node.")
            proof = proofs.get("ticketing")
            set_status("ticketing", "verified" if proof else "configured", "Firestore service tickets", proof.get("timestamp", "") if proof else "")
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
                            set_status(key, "verified", "Verified the configured Workspace resource.", now())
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
                if token:
                    proof = proofs.get("gmail")
                    set_status("gmail", "verified" if proof else "configured",
                               "Gmail accepted a live message." if proof else "Awaiting first Gmail send receipt.",
                               proof.get("timestamp", "") if proof else "")
        if live and zendesk_enabled():
            try:
                async with httpx.AsyncClient(timeout=5) as client:
                    await Zendesk(client).verify_connection()
                set_status("zendesk", "verified", "Authenticated Zendesk agent and ticket access verified.", now())
            except ZendeskAccessUnavailable:
                set_status("zendesk", "fallback", "FIRESTORE NATIVE", now())
            except ToolError as exc:
                set_status("zendesk", "unavailable", str(exc))
        return {"connectors": list(rows.values()), "proofLinks": links}
