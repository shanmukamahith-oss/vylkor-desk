"""Atomic device twin, bounded telemetry log and per-device command journal."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import deepcopy
from typing import Any, cast

from fastapi import HTTPException

from .customer_auth import read
from .field_data import rows
from .storage import Doc, FirestoreStore, MemoryStore, Store

DEVICES = "iot_devices"
HISTORY_LIMIT = 32
COMMAND_LIMIT = 32
_MIRRORS = {"_history": "telemetry_readings", "_commands": "commands"}


def require_device(device: Doc) -> None:
    if not device or device.get("removedAt"):
        raise HTTPException(404, "Device unavailable.")


async def load_device(store: Store, did: str) -> Doc:
    doc = await read(store, DEVICES, did)
    require_device(doc)
    return doc


async def owner_devices(store: Store, uid: str) -> list[Doc]:
    found = await rows(store, DEVICES, "ownerUid", uid, limit=None)
    return [row for row in found if not row.get("removedAt")]


async def mutate_device(store: Store, did: str, change: Callable[[Doc], None], *, command_id: str = "") -> Doc:
    """Read/modify/write across Cloud Run instances. A winning commit also mirrors its child documents."""
    def changed(previous: Doc, archived: Doc | None) -> Doc:
        result = deepcopy(previous)
        if archived:
            result.setdefault("_commands", {}).setdefault(command_id, deepcopy(archived))
        change(result)
        return result

    def mirrors(old: Doc, new: Doc) -> list[tuple[str, str, Doc | None]]:
        edits: list[tuple[str, str, Doc | None]] = []
        for attr, collection in _MIRRORS.items():
            before, after = old.get(attr, {}), new.get(attr, {})
            edits.extend((collection, key, value) for key, value in after.items() if value != before.get(key))
            if attr == "_history":
                edits.extend((collection, key, None) for key in before.keys() - after.keys())
        return edits

    if isinstance(store, MemoryStore):
        key = (DEVICES, did)
        previous = store.resources.get(key, {})
        archived = store.resources.get((f"{DEVICES}/{did}/commands", command_id)) if command_id else None
        result = changed(previous, archived)
        if previous != result:
            store.resources[key] = deepcopy(result)
            for col, index, value in mirrors(previous, result):
                child = (f"{DEVICES}/{did}/{col}", index)
                if value is None:
                    store.resources.pop(child, None)
                else:
                    store.resources[child] = deepcopy(value)
        return result

    if not isinstance(store, FirestoreStore):
        raise HTTPException(503, "Device storage unavailable.")
    from google.cloud import firestore
    ref = store.client.collection(DEVICES).document(did)

    def transact(tx: Any) -> Doc:
        previous = ref.get(transaction=tx).to_dict() or {}
        archived = None
        if command_id and command_id not in previous.get("_commands", {}):
            archived = ref.collection("commands").document(command_id).get(transaction=tx).to_dict()
        result = changed(previous, archived)
        if result != previous:
            tx.set(ref, result)
            for col, index, value in mirrors(previous, result):
                child = ref.collection(col).document(index)
                if value is None:
                    tx.delete(child)
                else:
                    tx.set(child, value)
        return result

    return cast(Doc, await asyncio.to_thread(firestore.transactional(transact), store.client.transaction()))
