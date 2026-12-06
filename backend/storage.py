"""Atomic session updates and daily, content-free operations counters."""
from __future__ import annotations

import asyncio
import copy
import os
from collections import Counter
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast
import time

from google.cloud import firestore

Doc = dict[str, Any]
Change = Callable[[Doc], None]
FIELDS = ("calls", "completed", "knownOutcomes", "fixed", "latencySum", "latencyCount")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def counters(doc: Doc) -> dict[str, int]:
    return dict(calls=int(doc["status"] != "ready"), completed=int(doc["status"] in {"completed", "resolved"}),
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
    if result.get("escalation") and doc.get("transcript") != result.get("transcript"):
        result["escalation"].update(updatedAt=result["updatedAt"], revision=result["_rev"])
    delta = {k: v - before[k] for k, v in counters(result).items() if v != before[k]}
    return result, delta


def provider_updates(old: Doc, new: Doc) -> dict[str, Doc]:
    """Publish only durable live receipts. Public connector health needs no caller data."""
    proofs: dict[str, Doc] = {}
    if new["mode"] != "live":
        return proofs
    def add(keys: tuple[str, ...], external: str, stamp: str, source: str | None = None) -> None:
        for key in keys:
            proofs[key] = {"provider": key, "externalId": external, "timestamp": stamp, "sourceMode": source}
    previous = {a["id"]: (a.get("success"), a.get("timestamp")) for a in old.get("actions", [])}
    names = {"book_dispatch": ("calendar",), "append_ledger": ("sheets",), "send_receipt": ("gmail",),
             "create_service_document": ("docs", "drive"), "generate_slides": ("slides",)}
    for action in new["actions"]:
        if not action.get("success") or action.get("mode") != "live" or previous.get(action["id"]) == (True, action.get("timestamp")):
            continue
        result = action["payload"]["result"]
        name, source = action["tool"], result.get("sourceMode")
        keys = names.get(name, ())
        if name in {"get_warranty", "search_sop"} and source == "google-drive-docs":
            keys = ("docs", "drive")
        elif name in {"check_appliance_sensors", "soft_reset_appliance"}:
            keys = ("home", "firestore") if source == "firestore-device-state" else ("home",)
        elif name in {"create_ticket", "update_ticket"}:
            keys = ("ticketing", "firestore") if source == "firestore-ticket" else ("ticketing", "zendesk")
        if result.get("externalId"):
            add(keys, result["externalId"], result["timestamp"], source)
    before, case = old.get("escalation") or {}, new.get("escalation") or {}
    if case != before and new.get("_storage") == "firestore":
        if not before:
            add(("firestore",), case["reference"], case["createdAt"], "firestore-escalation")
        known = {r["id"] for r in before.get("dispatches", []) if r.get("success")}
        for item in case.get("dispatches", []):
            if item.get("success") and item["id"] not in known and item.get("externalId"):
                add(({"ledger": "sheets", "gmail": "gmail", "zendesk": "zendesk", "calendar": "calendar"}[item["name"]],),
                    item["externalId"], item["timestamp"])
    return proofs


class Store(Protocol):
    name: str
    async def create(self, doc: Doc) -> None: ...
    async def get(self, sid: str) -> Doc: ...
    async def update(self, sid: str, change: Change) -> Doc: ...
    async def totals(self, mode: str) -> dict[str, int]: ...
    async def resource(self, collection: str, key: str, change: Change) -> Doc: ...
    async def inbox(self, limit: int) -> list[Doc]: ...
    async def escalation_by_reference(self, ref: str) -> Doc: ...
    async def provider_proofs(self) -> dict[str, Doc]: ...
    def listen(self, sid: str) -> AsyncGenerator[Doc, None]: ...
    def watch_inbox(self, limit: int) -> AsyncGenerator[list[Doc], None]: ...


class MemoryStore:
    name = "memory"

    def __init__(self) -> None:
        self.docs: dict[str, Doc] = {}
        self.days: dict[str, Counter[str]] = {}
        self.resources: dict[tuple[str, str], Doc] = {}
        self.escalations: dict[str, Doc] = {}
        self.proofs: dict[str, Doc] = {}
        self._signal = asyncio.Event()

    async def create(self, doc: Doc) -> None:
        if len(self.docs) >= 2048:
            oldest = next(iter(self.docs))
            del self.docs[oldest]
        self.docs[doc["id"]] = copy.deepcopy(doc)

    async def get(self, sid: str) -> Doc:
        return copy.deepcopy(self.docs[sid])

    async def update(self, sid: str, change: Change) -> Doc:
        result, delta = revise(self.docs[sid], change)
        if self.docs[sid] != result:
            self.proofs.update(provider_updates(self.docs[sid], result))
            self.docs[sid] = result
            if result.get("escalation"):
                self.escalations[sid] = copy.deepcopy(result["escalation"])
            self._signal.set()
            self._signal = asyncio.Event()
        if delta:
            self.days.setdefault(daily_key(result), Counter()).update(delta)
        return copy.deepcopy(result)

    async def totals(self, mode: str) -> dict[str, int]:
        totals: Counter[str] = Counter()
        for key in recent_keys(mode):
            totals.update(self.days.get(key, {}))
        return dict(totals)


    async def resource(self, collection: str, key: str, change: Change) -> Doc:
        value = copy.deepcopy(self.resources.get((collection, key), {}))
        change(value)
        self.resources[(collection, key)] = value
        return copy.deepcopy(value)

    async def inbox(self, limit: int) -> list[Doc]:
        return copy.deepcopy(sorted(self.escalations.values(), key=lambda row: row["updatedAt"], reverse=True)[:limit])

    async def escalation_by_reference(self, ref: str) -> Doc:
        case = next((r for r in self.escalations.values() if r["reference"] == ref), None)
        if not case:
            raise KeyError(ref)
        return copy.deepcopy(case)

    async def provider_proofs(self) -> dict[str, Doc]:
        return copy.deepcopy(self.proofs)

    async def listen(self, sid: str) -> AsyncGenerator[Doc, None]:
        revision = -1
        while True:
            event = self._signal
            value = await self.get(sid)
            if revision != value["_rev"]:
                revision = value["_rev"]
                yield value
            await event.wait()

    async def watch_inbox(self, limit: int) -> AsyncGenerator[list[Doc], None]:
        previous = None
        while True:
            event = self._signal
            rows = await self.inbox(limit)
            if previous != rows:
                previous = rows
                yield rows
            await event.wait()


class FirestoreStore:
    name = "firestore"

    def __init__(self) -> None:
        self.client = firestore.Client(project=os.getenv("GOOGLE_CLOUD_PROJECT") or None,
                                       database=os.getenv("FIRESTORE_DATABASE", "(default)"))
        self.sessions = self.client.collection("vylkor_sessions")
        self.days = self.client.collection("vylkor_daily")
        self.escalations = self.client.collection("escalations")
        self.proofs = self.client.collection("vylkor_connector_proofs")
        self._proof_cache: tuple[float, dict[str, Doc]] = (0.0, {})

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
                if updated.get("escalation") and old.get("escalation") != updated["escalation"]:
                    transaction.set(self.escalations.document(sid), updated["escalation"])
                for provider, evidence in provider_updates(old, updated).items():
                    transaction.set(self.proofs.document(provider), evidence)
                    self._proof_cache = (0.0, {})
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


    async def resource(self, collection: str, key: str, change: Change) -> Doc:
        if collection not in {"vylkor_devices", "vylkor_tickets"}:
            raise ValueError("Unknown resource collection.")
        ref = self.client.collection(collection).document(key)
        def commit(transaction: Any) -> None:
            snapshot = ref.get(transaction=transaction)
            current = (snapshot.to_dict() or {}) if snapshot.exists else {}
            result = copy.deepcopy(current)
            change(result)
            if current != result:
                transaction.set(ref, result)
        await asyncio.to_thread(firestore.transactional(commit), self.client.transaction())
        return self.value(await asyncio.to_thread(ref.get))

    def _inbox_query(self, limit: int) -> Any:
        return self.escalations.order_by("updatedAt", direction=firestore.Query.DESCENDING).limit(limit)

    async def inbox(self, limit: int) -> list[Doc]:
        return await asyncio.to_thread(lambda: [self.value(doc) for doc in self._inbox_query(limit).stream()])

    async def escalation_by_reference(self, ref: str) -> Doc:
        from google.cloud.firestore_v1.base_query import FieldFilter
        def find() -> Doc:
            query = self.escalations.where(filter=FieldFilter("reference", "==", ref)).limit(1)
            row = next(query.stream(), None)
            if row is None:
                raise KeyError(ref)
            return self.value(row)
        return await asyncio.to_thread(find)

    async def provider_proofs(self) -> dict[str, Doc]:
        if time.monotonic() < self._proof_cache[0]:
            return copy.deepcopy(self._proof_cache[1])
        values = await asyncio.to_thread(lambda: {s.id: self.value(s) for s in self.proofs.limit(12).stream()})
        self._proof_cache = (time.monotonic() + 15, values)
        return copy.deepcopy(values)

    async def _watch(self, query: Any) -> AsyncGenerator[list[Doc], None]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[list[Doc]] = asyncio.Queue(maxsize=1)
        def publish(rows: list[Doc]) -> None:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(rows)
        def receive(snapshots: Any, changes: Any, read_time: Any) -> None:
            rows = [self.value(row) for row in snapshots if row.exists]
            if not loop.is_closed():
                loop.call_soon_threadsafe(publish, rows)
        watcher = await asyncio.to_thread(query.on_snapshot, receive)
        try:
            while True:
                yield await queue.get()
        finally:
            await asyncio.to_thread(watcher.unsubscribe)

    async def listen(self, sid: str) -> AsyncGenerator[Doc, None]:
        stream = self._watch(self.sessions.document(sid))
        try:
            async for rows in stream:
                if not rows:
                    raise KeyError(sid)
                yield rows[0]
        finally:
            await stream.aclose()

    async def watch_inbox(self, limit: int) -> AsyncGenerator[list[Doc], None]:
        stream = self._watch(self._inbox_query(limit))
        try:
            async for rows in stream:
                yield rows
        finally:
            await stream.aclose()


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
