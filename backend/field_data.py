"""Firestore-backed operations settings, scoped lists and durable effect receipts."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import os
from typing import Any, cast
from uuid import uuid4

from fastapi import HTTPException
import httpx

from vylkor_mcp.http import ProviderHTTPError
from .storage import Doc, FirestoreStore, MemoryStore, Store, now

ROLE_NAMES = {"customer", "technician", "supervisor", "admin"}
STAFF = "vylkor_staff"
CONFIG = "vylkor_admin"
CALLBACKS = "scheduled_callbacks"
OWNER = "owner"
DEFAULTS: Doc = {"refundThreshold": 5000, "workingStart": "09:00", "workingEnd": "18:00"}


def email_key(email: str) -> str:
    return sha256(email.strip().casefold().encode()).hexdigest()


def owner_email() -> str:
    return os.getenv("VYLKOR_SUPERVISOR_ACCOUNT", "").strip().casefold()


async def doc_read(store: Store, collection: str, key: str) -> Doc:
    from .customer_auth import read
    return await read(store, collection, key)


async def role_for(store: Store, email: str) -> str:
    if email.strip().casefold() == owner_email() and owner_email():
        return "admin"
    data = await doc_read(store, STAFF, email_key(email))
    role = data.get("role")
    return role if isinstance(role, str) and role in ROLE_NAMES else "customer"


async def settings(store: Store) -> Doc:
    return {**DEFAULTS, **await doc_read(store, CONFIG, "settings")}


def query(store: FirestoreStore, collection: str, field: str | None, value: str | None, limit: int | None) -> Any:
    result: Any = store.client.collection(collection)
    if field:
        from google.cloud.firestore_v1.base_query import FieldFilter
        result = result.where(filter=FieldFilter(field, "==", value))
    return result.limit(limit) if limit is not None else result


async def rows(store: Store, collection: str, field: str | None = None, value: str | None = None,
               limit: int | None = 500) -> list[Doc]:
    if isinstance(store, MemoryStore):
        return [deepcopy(data) for (kind, _), data in store.resources.items()
                if kind == collection and (field is None or data.get(field) == value)][:limit]
    if isinstance(store, FirestoreStore):
        q = query(store, collection, field, value, limit)
        return await asyncio.to_thread(lambda: [dict(snap.to_dict()) for snap in q.stream()])
    raise HTTPException(503, "Field service storage is unavailable.")


async def watch(store: Store, collection: str, field: str, value: str) -> AsyncGenerator[list[Doc], None]:
    if isinstance(store, FirestoreStore):
        stream = store._watch(query(store, collection, field, value, 500))
        try:
            async for result in stream:
                yield result
        finally:
            await stream.aclose()
    else:
        previous = None
        while True:
            current = await rows(store, collection, field, value)
            if previous != current:
                previous = current
                yield current
            await asyncio.sleep(.5)


async def effect(store: Store, collection: str, key: str, name: str, execute: Callable[[], Awaitable[Doc]],
                 *, replayable: bool = False, before_claim: Callable[[Doc], None] | None = None) -> Doc:
    """Claim once. A lost Gmail response requires reconciliation, never blind redelivery."""
    token = uuid4().hex
    def claim(data: Doc) -> None:
        if not data:
            raise HTTPException(404, "Record unavailable.")
        if before_claim is not None:
            before_claim(data)
        ledger = data.setdefault("_effects", {})
        previous = ledger.get(name, {})
        if previous.get("state") == "done":
            return
        stale = previous.get("updatedAt", "") < (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
        if previous.get("state") in {"sending", "review"} and not (replayable and stale):
            raise HTTPException(503, "A recorded provider action is pending confirmation.")
        ledger[name] = {"state": "sending", "token": token, "updatedAt": now()}
    reserved = await store.resource(collection, key, claim)
    entry = reserved["_effects"][name]
    if entry.get("state") == "done":
        return cast(Doc, entry["receipt"])
    if entry.get("token") != token:
        raise HTTPException(409, "A concurrent provider action is in progress.")
    def finish(data: Doc, state: str, receipt: Doc) -> None:
        current = data["_effects"].get(name, {})
        if current.get("token") == token:
            current.update(state=state, receipt=receipt, updatedAt=now())
    try:
        receipt = await execute()
    except Exception as exc:
        # Definitive rejection permits retry. Unknown acceptance of non-idempotent
        # mail is preserved for review with its deterministic Message-ID.
        definite = isinstance(exc, ProviderHTTPError) and exc.status_code in {400,401,403,404,429}
        if isinstance(exc, httpx.HTTPStatusError):
            definite = exc.response.status_code in {400,401,403,404,429}
        await store.resource(collection, key, lambda d: finish(d, "retry" if replayable or definite else "review", {}))
        raise HTTPException(503, "The operation was saved. A provider acknowledgement is pending.") from exc
    await store.resource(collection, key, lambda d: finish(d, "done", receipt))
    return receipt
