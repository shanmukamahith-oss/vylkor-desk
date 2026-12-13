"""Atomic session updates and daily, content-free operations counters."""
from __future__ import annotations

import asyncio
import copy
import json
import os
import random
from collections import Counter
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cached_property
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, cast
import time

if TYPE_CHECKING:
    from google.cloud import firestore

Doc = dict[str, Any]
Change = Callable[[Doc], None]
FIELDS = ("calls", "completed", "knownOutcomes", "fixed", "latencySum", "latencyCount")
RESOURCE_COLLECTIONS = {"iot_alerts", "vylkor_staff_updates", "vylkor_urgent_email_routes", "tickets", "bookings", "vylkor_dispatch_slots", "appliances", "appliance_diagnostics",
                        "vylkor_admin", "vylkor_resolutions", "vylkor_staff", "scheduled_callbacks", "users", "vylkor_phone_activity", "vylkor_phone_codes", "vylkor_geocode_limits"}


# Scoped to one customer scheduling request. A successful provider call never
# relies on a cached read alone: Firestore must accept the exact version claim.
_callback_versions: ContextVar[dict[tuple[int, str], tuple[Doc, datetime]] | None] = ContextVar(
    "callback_versions", default=None)


@contextmanager
def callback_journal() -> Iterator[None]:
    token = _callback_versions.set({})
    try:
        yield
    finally:
        _callback_versions.reset(token)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def counters(doc: Doc) -> dict[str, int]:
    if doc.get("sourceChannel") == "iot":
        return dict(calls=0, completed=0, knownOutcomes=0, fixed=0, latencySum=0, latencyCount=0)
    resolved = doc["status"] in {"completed", "resolved"}
    qualified = resolved and (doc.get("_fixed") is not None or bool(doc.get("escalation")))
    fixed = qualified and not doc.get("escalation") and doc.get("_fixed") is True
    return dict(calls=int(doc["status"] != "ready"), completed=int(doc["status"] in {"completed", "resolved"}),
                knownOutcomes=int(qualified), fixed=int(bool(fixed)),
                latencySum=doc["_latencySum"], latencyCount=doc["_latencyCount"])


def daily_key(doc: Doc) -> str:
    scope = "customer" if doc.get("customerUid") or doc.get("sourceChannel") == "google-cx" else doc["mode"]
    return f'{scope}-{doc["createdAt"][:10]}'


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
    if result.get("_specialistCase") and doc.get("_specialistCase") != result["_specialistCase"]:
        result["_specialistCase"]["revision"] = result["_rev"]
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
    names = {"book_dispatch": ("calendar",), "append_ledger": ("sheets",), "send_receipt": ("gmail",), "send_dispatch": ("gmail",),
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
        elif name == "diagnose_or_reset_appliance" and source in {"LIVE CONNECTED TELEMETRY NODE", "LIVE GOOGLE SDM"}:
            keys = ("telemetry",)
        elif name == "diagnose_or_reset_appliance" and source == "firestore-diagnostic-record":
            keys = ("firestore",)
        elif name in {"create_ticket", "update_ticket"}:
            keys = ("ticketing", "firestore")
        if result.get("externalId"):
            add(keys, result["externalId"], result["timestamp"], source)
    before, case = old.get("escalation") or {}, new.get("escalation") or {}
    if case != before and new.get("_storage") == "firestore":
        if not before:
            add(("firestore",), case["reference"], case["createdAt"], "firestore-escalation")
        known = {r["id"] for r in before.get("dispatches", []) if r.get("success")}
        for item in case.get("dispatches", []):
            if item.get("success") and item["id"] not in known and item.get("externalId") and item["name"] in {"ledger","gmail","calendar"}:
                add(({"ledger": "sheets", "gmail": "gmail", "calendar": "calendar"}[item["name"]],),
                    item["externalId"], item["timestamp"])
    return proofs


def customer_history(uid: str, rows: list[tuple[str, Doc]], reference: str | None = None) -> list[Doc]:
    history: list[Doc] = []
    for collection, row in rows:
        if not uid or row.get("customerUid") != uid or row.get("_qaArchived"):
            continue
        zendesk_id = "ZD-" + str(row["zendeskTicketId"]) if row.get("zendeskTicketId") else None
        if reference and reference.upper().removeprefix("#") not in {row.get("ticketId"), row.get("reference"), zendesk_id}:
            continue
        history.append({
            "kind": {"tickets":"ticket", "bookings":"booking", "escalations":"escalation"}[collection],
            **({"callerConnected": row["callerConnected"]} if collection == "escalations" and "callerConnected" in row else {}),
            **{k:row[k] for k in ("ticketId","reference","slot","appliance","assignedSpecialist","workspaceStatus","zendeskTicketId","zendeskTenant","zendeskExternalId") if row.get(k)},
            "status":row.get("status") or row.get("state", "open"),
            "queue":row.get("queue") or row.get("route") or "",
            "latestUpdate":row.get("latestUpdate") or row.get("issue") or row.get("confirmation", ""),
            "updatedAt":row.get("updatedAt") or row.get("createdAt", ""),
        })
    return sorted(history, key=lambda item: item["updatedAt"], reverse=True)


def inbox_rank(row: Doc) -> tuple[bool, str]:
    return (bool(row.get("priority") == "urgent" and row.get("status") not in {"resolved", "closed", "completed"}),
            str(row.get("updatedAt", "")))


def merged_inbox(*groups: list[Doc], limit: int, technical: bool = False) -> list[Doc]:
    by_ref = {case["reference"]:case for rows in groups for case in rows if not case.get("_qaArchived")
              and (not technical or case.get("reason") == "TECHNICAL_SPECIALIST")}
    return sorted(by_ref.values(), key=inbox_rank, reverse=True)[:limit]


def verify_booking_owner(ticket: Doc, booking: Doc) -> None:
    if not booking["customerUid"] or any(ticket.get(k) != booking[k] for k in ("customerUid", "sessionId", "ticketId")):
        raise ValueError("Booking ownership does not match the ticket.")


def public_visit_fields(row: Doc, reference: str) -> Doc:
    if not row.get("slot") or row.get("reference") != reference or row.get("_qaArchived"):
        raise KeyError(reference)
    return {"reference":reference, "slot":row["slot"], "status":row.get("status", "scheduled")}


class Store(Protocol):
    name: str
    async def create(self, doc: Doc) -> None: ...
    async def get(self, sid: str) -> Doc: ...
    async def update(self, sid: str, change: Change) -> Doc: ...
    async def totals(self, mode: str) -> dict[str, int]: ...
    async def resource(self, collection: str, key: str, change: Change) -> Doc: ...
    async def record_booking(self, booking: Doc) -> None: ...
    async def read_customer_records(self, uid: str, ticket_id: str | None = None) -> list[Doc]: ...
    async def linked_booking_tickets(self, tenant: str, after: str, limit: int) -> list[tuple[str, Doc]]: ...
    async def public_visit(self, reference: str) -> Doc: ...
    async def inbox(self, limit: int, *, technical: bool = False) -> list[Doc]: ...
    async def escalation_by_reference(self, ref: str) -> Doc: ...
    async def provider_proofs(self) -> dict[str, Doc]: ...
    def listen(self, sid: str) -> AsyncGenerator[Doc, None]: ...
    def watch_inbox(self, limit: int, *, technical: bool = False) -> AsyncGenerator[list[Doc], None]: ...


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
            if case := result.get("_specialistCase"):
                self.escalations[case["reference"]] = copy.deepcopy(case)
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
        if collection not in RESOURCE_COLLECTIONS:
            raise ValueError("Unknown resource collection.")
        value = copy.deepcopy(self.resources.get((collection, key), {}))
        change(value)
        self.resources[(collection, key)] = value
        return copy.deepcopy(value)

    async def record_booking(self, booking: Doc) -> None:
        ticket = self.resources[("tickets", booking["ticketId"])]
        verify_booking_owner(ticket, booking)
        existing = self.resources.get(("bookings", booking["reference"]))
        if existing:
            verify_booking_owner(existing, booking)
            return
        self.resources[("bookings",booking["reference"])] = copy.deepcopy(booking)
        ticket.update(state="scheduled",slot=booking["slot"],latestUpdate=booking["latestUpdate"],updatedAt=booking["updatedAt"])

    async def read_customer_records(self, uid: str, ticket_id: str | None = None) -> list[Doc]:
        rows = [(collection, value) for (collection, _), value in self.resources.items() if collection in {"tickets","bookings"}]
        rows.extend(("escalations", value) for value in self.escalations.values())
        return customer_history(uid, rows, ticket_id)

    async def linked_booking_tickets(self, tenant: str, after: str, limit: int) -> list[tuple[str, Doc]]:
        return [(key, copy.deepcopy(row)) for (collection, key), row in sorted(self.resources.items())
                if collection == "tickets" and row.get("zendeskTenant") == tenant and key > after][:limit]

    async def public_visit(self, reference: str) -> Doc:
        return public_visit_fields(self.resources.get(("bookings", reference), {}), reference)

    async def inbox(self, limit: int, *, technical: bool = False) -> list[Doc]:
        return copy.deepcopy(merged_inbox(list(self.escalations.values()), limit=limit, technical=technical))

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

    async def watch_inbox(self, limit: int, *, technical: bool = False) -> AsyncGenerator[list[Doc], None]:
        previous = None
        while True:
            event = self._signal
            rows = await self.inbox(limit, technical=technical)
            if previous != rows:
                previous = rows
                yield rows
            await event.wait()


class FirestoreStore:
    name = "firestore"

    def __init__(self, client: firestore.Client | None = None) -> None:
        self._client = client
        self._proof_cache: tuple[float, dict[str, Doc]] = (0.0, {})

    @cached_property
    def client(self) -> firestore.Client:
        if self._client is not None:
            return self._client
        from google.cloud import firestore
        return firestore.Client(project=os.getenv("GOOGLE_CLOUD_PROJECT") or None,
                                database=os.getenv("FIRESTORE_DATABASE", "(default)"))

    @cached_property
    def sessions(self) -> Any:
        return self.client.collection("vylkor_sessions")

    @cached_property
    def days(self) -> Any:
        return self.client.collection("vylkor_daily")

    @cached_property
    def escalations(self) -> Any:
        return self.client.collection("escalations")

    @cached_property
    def proofs(self) -> Any:
        return self.client.collection("vylkor_connector_proofs")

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
        from google.api_core.exceptions import Aborted
        from google.cloud import firestore
        from google.cloud.firestore_v1.base_transaction import MAX_ATTEMPTS
        ref = self.sessions.document(sid)

        def commit(transaction: Any) -> Doc:
            old = self.value(ref.get(transaction=transaction))
            updated, delta = revise(old, change)
            if updated is not old:
                transaction.set(ref, updated)
                if updated.get("escalation") and old.get("escalation") != updated["escalation"]:
                    transaction.set(self.escalations.document(sid), updated["escalation"])
                if (specialist := updated.get("_specialistCase")) and old.get("_specialistCase") != specialist:
                    transaction.set(self.escalations.document(specialist["reference"]), specialist)
                for provider, evidence in provider_updates(old, updated).items():
                    transaction.set(self.proofs.document(provider), evidence)
                    self._proof_cache = (0.0, {})
                if delta:
                    transaction.set(self.days.document(daily_key(updated)),
                                    {k: firestore.Increment(v) for k, v in delta.items()}, merge=True)
            return updated

        async def run_transaction() -> Doc:
            return cast(Doc, await asyncio.to_thread(firestore.transactional(commit), self.client.transaction()))

        try:
            return await run_transaction()
        except ValueError as exc:
            # The pinned SDK raises this pair only after the server rejected all five
            # commit attempts. A deadline, validation error, or unknown outcome must propagate.
            if not isinstance(exc.__cause__, Aborted) or str(exc) != f"Failed to commit transaction in {MAX_ATTEMPTS} attempts.":
                raise
        print(json.dumps({"event":"firestore_session_contention_retry", "sdkAttempts":MAX_ATTEMPTS}), flush=True)
        await asyncio.sleep(random.uniform(0.12, 0.45))
        # A fresh transaction re-reads the current session and repeats only Firestore changes.
        return await run_transaction()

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
        if collection not in RESOURCE_COLLECTIONS:
            raise ValueError("Unknown resource collection.")
        from google.cloud import firestore
        ref = self.client.collection(collection).document(key)
        versions = _callback_versions.get() if collection == "scheduled_callbacks" else None
        if versions is not None:
            version_key = (id(self), key)
            known = versions.pop(version_key, None)
            accepted = await asyncio.to_thread(self._write_callback, ref, change, known)
            if accepted is not None:
                row, version = accepted
                versions[version_key] = (copy.deepcopy(row), version)
                return row
        def commit(transaction: Any) -> Doc:
            snapshot = ref.get(transaction=transaction)
            current = (snapshot.to_dict() or {}) if snapshot.exists else {}
            result: Doc = copy.deepcopy(current)
            change(result)
            if current != result:
                transaction.set(ref, result)
            elif not snapshot.exists:
                raise KeyError(key)
            # transactional() returns only the winning attempt after Firestore commits.
            return result

        return cast(Doc, await asyncio.to_thread(firestore.transactional(commit), self.client.transaction()))

    def _write_callback(self, ref: Any, change: Change, known: tuple[Doc, datetime] | None) -> tuple[Doc, datetime] | None:
        """Replace the extra begin/read RPCs with an update-time precondition on this one document."""
        from google.api_core.exceptions import Aborted, AlreadyExists, FailedPrecondition, NotFound
        from google.cloud import firestore

        if known is None:
            snap = ref.get()
            current, version = snap.to_dict() or {}, snap.update_time
        else:
            current, version = known
        updated = copy.deepcopy(current)
        try:
            change(updated)
        except Exception:
            if known is None:
                raise
            # An older version cannot authorize a rejection either. Retry in the transaction.
            return None
        if updated == current:
            if known is not None:
                return None  # Validate an apparent no-op against the live document.
            if version is None:
                raise KeyError(ref.id)
            return updated, version
        try:
            if version is None:
                written = ref.create(updated)
            else:
                patch = {self.client.field_path(k): v for k, v in updated.items() if k not in current or current[k] != v}
                patch.update({self.client.field_path(k): firestore.DELETE_FIELD for k in current.keys() - updated.keys()})
                written = ref.update(patch, option=self.client.write_option(last_update_time=version))
            return updated, written.update_time
        except (Aborted, AlreadyExists, FailedPrecondition, NotFound):
            # A concurrent reschedule or task won. Re-evaluate the original claim on the latest row.
            return None

    async def record_booking(self, booking: Doc) -> None:
        from google.cloud import firestore
        ticket = self.client.collection("tickets").document(booking["ticketId"])
        visit = self.client.collection("bookings").document(booking["reference"])
        def commit(transaction: Any) -> None:
            current = self.value(ticket.get(transaction=transaction))
            verify_booking_owner(current, booking)
            existing = visit.get(transaction=transaction)
            if existing.exists:
                verify_booking_owner(self.value(existing), booking)
                return
            transaction.set(visit,booking)
            transaction.update(ticket,{"state":"scheduled","slot":booking["slot"],"latestUpdate":booking["latestUpdate"],"updatedAt":booking["updatedAt"]})
        await asyncio.to_thread(firestore.transactional(commit), self.client.transaction())

    async def read_customer_records(self, uid: str, ticket_id: str | None = None) -> list[Doc]:
        from google.cloud.firestore_v1.base_query import FieldFilter
        if not uid:
            return []
        def read(collection: str) -> list[tuple[str, Doc]]:
            # Each query requires only the built-in uid equality index.
            query = self.client.collection(collection).where(filter=FieldFilter("customerUid", "==", uid))
            return [(collection, self.value(row)) for row in query.stream()]
        groups = await asyncio.gather(*(asyncio.to_thread(read, c) for c in ("tickets", "bookings", "escalations")))
        return customer_history(uid, [row for group in groups for row in group], ticket_id)

    async def linked_booking_tickets(self, tenant: str, after: str, limit: int) -> list[tuple[str, Doc]]:
        from google.cloud.firestore_v1.base_query import FieldFilter

        def page() -> list[tuple[str, Doc]]:
            tickets = self.client.collection("tickets")
            query = (tickets.where(filter=FieldFilter("zendeskTenant", "==", tenant))
                     .order_by("__name__").select(["zendeskTicketId", "zendeskExternalId", "customerUid"]))
            if after:
                query = query.start_after({"__name__": tickets.document(after)})
            return [(row.id, self.value(row)) for row in query.limit(limit).stream()]

        return await asyncio.to_thread(page)

    async def public_visit(self, reference: str) -> Doc:
        snapshot = await asyncio.to_thread(self.client.collection("bookings").document(reference).get)
        return public_visit_fields(snapshot.to_dict() or {}, reference)

    def _inbox_query(self, limit: int) -> Any:
        from google.cloud import firestore
        return self.escalations.order_by("updatedAt", direction=firestore.Query.DESCENDING).limit(limit)

    async def inbox(self, limit: int, *, technical: bool = False) -> list[Doc]:
        from google.cloud.firestore_v1.base_query import FieldFilter
        def read() -> list[Doc]:
            # Legacy rows lack the new field. Include them while prioritizing all open urgent cases.
            if technical:
                specialists = self.escalations.where(filter=FieldFilter("reason", "==", "TECHNICAL_SPECIALIST"))
                return merged_inbox([self.value(doc) for doc in specialists.stream()], limit=limit)
            urgent = self.escalations.where(filter=FieldFilter("priority", "==", "urgent"))
            return merged_inbox([self.value(doc) for doc in urgent.stream()],
                                [self.value(doc) for doc in self._inbox_query(limit).stream()], limit=limit)
        return await asyncio.to_thread(read)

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

    async def watch_inbox(self, limit: int, *, technical: bool = False) -> AsyncGenerator[list[Doc], None]:
        # Watch urgent and legacy entries together so either kind wakes the restricted projection.
        from google.cloud.firestore_v1.base_query import FieldFilter
        query = self.escalations.where(filter=FieldFilter("reason", "==", "TECHNICAL_SPECIALIST")) if technical else self.escalations
        stream = self._watch(query)
        try:
            async for rows in stream:
                yield merged_inbox(rows, limit=limit)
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
        store = FirestoreStore()
        if mode == "auto":
            # Preserve local development fallback if ADC is unavailable.
            _ = store.client
        return store
    except Exception:
        if mode == "auto" and not os.getenv("K_SERVICE"):
            return MemoryStore()
        raise
