"""Atomic session updates and daily, content-free operations counters."""
from __future__ import annotations

import asyncio
import copy
import os
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast

from google.cloud import firestore

Doc = dict[str, Any]
Change = Callable[[Doc], None]
FIELDS = ("calls", "completed", "knownOutcomes", "fixed", "latencySum", "latencyCount")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def counters(doc: Doc) -> dict[str, int]:
    return dict(calls=int(doc["status"] != "ready"), completed=int(doc["status"] == "completed"),
                knownOutcomes=int(doc.get("_fixed") is not None), fixed=int(doc.get("_fixed") is True),
                latencySum=doc["_latencySum"], latencyCount=doc["_latencyCount"])


def daily_key(doc: Doc) -> str:
    return f'{doc["mode"]}-{doc["createdAt"][:10]}'


def recent_keys(mode: str) -> list[str]:
    today = datetime.now(UTC).date()
    return [f"{mode}-{today - timedelta(days=i)}" for i in range(7)]


def revise(doc: Doc, change: Change) -> tuple[Doc, dict[str, int]]:
    before = counters(doc)
    result = copy.deepcopy(doc)
    change(result)
    if doc == result:
        return doc, {}
    result["updatedAt"] = now()
    result["_rev"] += 1
    delta = {k: v - before[k] for k, v in counters(result).items() if v != before[k]}
    return result, delta


class Store(Protocol):
    name: str
    async def create(self, doc: Doc) -> None: ...
    async def get(self, sid: str) -> Doc: ...
    async def update(self, sid: str, change: Change) -> Doc: ...
    async def totals(self, mode: str) -> dict[str, int]: ...


class MemoryStore:
    name = "memory"

    def __init__(self) -> None:
        self.docs: dict[str, Doc] = {}
        self.days: dict[str, Counter[str]] = {}

    async def create(self, doc: Doc) -> None:
        if len(self.docs) >= 2048:
            oldest = next(iter(self.docs))
            del self.docs[oldest]
        self.docs[doc["id"]] = copy.deepcopy(doc)

    async def get(self, sid: str) -> Doc:
        return copy.deepcopy(self.docs[sid])

    async def update(self, sid: str, change: Change) -> Doc:
        result, delta = revise(self.docs[sid], change)
        self.docs[sid] = result
        if delta:
            self.days.setdefault(daily_key(result), Counter()).update(delta)
        return copy.deepcopy(result)

    async def totals(self, mode: str) -> dict[str, int]:
        totals: Counter[str] = Counter()
        for key in recent_keys(mode):
            totals.update(self.days.get(key, {}))
        return dict(totals)


class FirestoreStore:
    name = "firestore"

    def __init__(self) -> None:
        self.client = firestore.Client(project=os.getenv("GOOGLE_CLOUD_PROJECT") or None,
                                       database=os.getenv("FIRESTORE_DATABASE", "(default)"))
        self.sessions = self.client.collection("vylkor_sessions")
        self.days = self.client.collection("vylkor_daily")

    async def create(self, doc: Doc) -> None:
        await asyncio.to_thread(self.sessions.document(doc["id"]).create, doc)

    @staticmethod
    def value(snapshot: Any) -> Doc:
        if not snapshot.exists:
            raise KeyError(snapshot.id)
        return cast(Doc, snapshot.to_dict())

    async def get(self, sid: str) -> Doc:
        return self.value(await asyncio.to_thread(self.sessions.document(sid).get))

    async def update(self, sid: str, change: Change) -> Doc:
        ref = self.sessions.document(sid)

        def commit(transaction: Any) -> Doc:
            old = self.value(ref.get(transaction=transaction))
            updated, delta = revise(old, change)
            if updated is not old:
                transaction.set(ref, updated)
                if delta:
                    transaction.set(self.days.document(daily_key(updated)),
                                    {k: firestore.Increment(v) for k, v in delta.items()}, merge=True)
            return updated

        return cast(Doc, await asyncio.to_thread(firestore.transactional(commit), self.client.transaction()))

    async def totals(self, mode: str) -> dict[str, int]:
        def read() -> dict[str, int]:
            total: Counter[str] = Counter()
            refs = [self.days.document(key) for key in recent_keys(mode)]
            for snapshot in self.client.get_all(refs):
                if snapshot.exists:
                    total.update(snapshot.to_dict())
            return dict(total)
        return await asyncio.to_thread(read)


def configured_store() -> Store:
    mode = os.getenv("VYLKOR_STORAGE", "firestore" if os.getenv("K_SERVICE") else "auto")
    if mode == "memory":
        return MemoryStore()
    if mode not in {"auto", "firestore"}:
        raise ValueError("VYLKOR_STORAGE must be auto, firestore, or memory")
    if mode == "auto" and not (os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("FIRESTORE_EMULATOR_HOST")):
        return MemoryStore()
    try:
        return FirestoreStore()
    except Exception:
        if mode == "auto" and not os.getenv("K_SERVICE"):
            return MemoryStore()
        raise
