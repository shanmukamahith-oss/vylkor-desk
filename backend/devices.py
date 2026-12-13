"""Owner-scoped appliance telemetry and acknowledged commands across Cloud Run instances."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
import hashlib
import hmac
import re
import secrets
import time
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from vylkor_mcp.categories import CATEGORIES
from vylkor_mcp.common import ToolError, fingerprint
from .customer_auth import identity_from_connection, origin_allowed, read
from .device_intent import telemetry_intent
from .device_sdm import binding, read_nest
from .storage import Doc, FirestoreStore, Store, now

FRESH_SECONDS = 45
COMMAND_SECONDS = 16
ID = r"NODE-[0-9A-F]{24}"
COMMAND = r"[a-zA-Z0-9_-]{16,80}"
COLLECTION = "appliances"
SOURCE = "LIVE CONNECTED TELEMETRY NODE"
Operation = Literal["diagnose", "soft_reset"]
Kind = Literal["browser", "hardware"]
KINDS: tuple[Kind, Kind] = ("hardware", "browser")


class DeviceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)


class Enrollment(DeviceInput):
    appliance: str = Field(min_length=1, max_length=40)
    kind: Kind = "browser"

    @field_validator("appliance")
    @classmethod
    def category(cls, appliance: str) -> str:
        if appliance not in CATEGORIES:
            raise ValueError("Choose a supported appliance.")
        return appliance


class Readings(DeviceInput):
    ambientC: float | None = Field(default=None, ge=-100, le=180)
    coilC: float | None = Field(default=None, ge=-120, le=250)
    compressorAmps: float | None = Field(default=None, ge=0, le=1000)
    refrigerantKpa: float | None = Field(default=None, ge=0, le=20000)
    wifiRssiDbm: float | None = Field(default=None, ge=-150, le=0)
    errorCodes: list[str] | None = Field(default=None, max_length=12)
    uptimeSeconds: float | None = Field(default=None, ge=0, le=1000000000)
    networkOnline: bool | None = None
    networkRttMs: float | None = Field(default=None, ge=0, le=60000)

    @field_validator("errorCodes")
    @classmethod
    def valid_codes(cls, codes: list[str] | None) -> list[str] | None:
        if codes and not all(re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", c) for c in codes):
            raise ValueError("Fault codes must be short alphanumeric identifiers.")
        return codes


class Sample(DeviceInput):
    bootId: str = Field(pattern="^" + COMMAND + "$")
    measuredAtMs: int = Field(gt=0)
    sensors: Readings
    ack: str | None = Field(default=None, pattern="^" + COMMAND + "$")

    @model_validator(mode="after")
    def measured(self) -> Sample:
        if not self.sensors.model_dump(exclude_none=True):
            raise ValueError("A measured reading is required.")
        return self


class CommandRequest(DeviceInput):
    operation: Operation
    requestId: str = Field(pattern="^" + COMMAND + "$")
    requestedAtMs: int = Field(gt=0)


class NodeError(ToolError):
    def __init__(self, detail: str, status: int = 409):
        self.status = status
        super().__init__(detail)


def node_id(owner: str, appliance: str, kind: Kind) -> str:
    return "NODE-" + fingerprint(owner, appliance, {"kind": kind})[:24].upper()


def safe_view(doc: Doc) -> Doc:
    state = {k: doc[k] for k in ("id", "kind", "appliance", "seenAt", "sample", "lastCommand") if k in doc}
    state.update(sourceMode=SOURCE, online=fresh(doc))
    return state


def fresh(doc: Doc) -> bool:
    return bool(doc.get("attached") and time.time() - doc.get("seenAt", 0) <= FRESH_SECONDS)


def owned(doc: Doc, owner: str) -> None:
    if not owner or doc.get("owner") != owner:
        raise NodeError("This appliance is unavailable.", 404)


def current(doc: Doc) -> Doc | None:
    pending: Doc | None = doc.get("pending")
    if pending and pending["until"] >= time.time():
        return pending
    return None


def device_bearer_request(req: Request) -> bool:
    return bool(req.method == "POST" and re.fullmatch(r"/api/devices/" + ID + "/telemetry", req.url.path)
                and not req.headers.get("origin") and not req.headers.get("cookie")
                and req.headers.get("authorization", "").startswith("Bearer "))


async def watch(store: Store, did: str) -> AsyncGenerator[Doc, None]:
    if not isinstance(store, FirestoreStore):
        previous: Doc | None = None
        while True:
            doc = await read(store, COLLECTION, did)
            if doc != previous:
                previous = doc
                yield doc
            await asyncio.sleep(.05)
    else:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Doc] = asyncio.Queue(maxsize=1)
        def place(doc: Doc) -> None:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(doc)
        def receive(snaps: Any, changes: Any, stamp: Any) -> None:
            if snaps and not loop.is_closed():
                loop.call_soon_threadsafe(place, dict(snaps[0].to_dict() or {}))
        subscription = await asyncio.to_thread(store.client.collection(COLLECTION).document(did).on_snapshot, receive)
        try:
            while True:
                yield await queue.get()
        finally:
            await asyncio.to_thread(subscription.unsubscribe)


async def register(store: Store, owner: str, data: Enrollment) -> Doc:
    did = node_id(owner, data.appliance, data.kind)
    token = secrets.token_urlsafe(32) if data.kind == "hardware" else ""
    def enroll(doc: Doc) -> None:
        if doc:
            owned(doc, owner)
        else:
            doc.update(id=did, owner=owner, appliance=data.appliance, kind=data.kind, attached=False)
        if token:
            doc.update(attached=False, pending=None, sample=None, keyHash=hashlib.sha256(token.encode()).hexdigest(), keyExpires=time.time() + 86400)
    row = await store.resource(COLLECTION, did, enroll)
    return {**safe_view(row), **({"deviceToken": token, "keyExpires": row["keyExpires"]} if token else {})}


def accept_sample(doc: Doc, data: Sample, *, kind: Kind, credential: str) -> None:
    at = time.time()
    if kind != doc.get("kind") or not credential:
        raise NodeError("Device authorization is unavailable.", 401)
    if kind == "hardware":
        digest = hashlib.sha256(credential.encode()).hexdigest()
        if doc.get("keyExpires", 0) < at or not hmac.compare_digest(doc.get("keyHash", ""), digest):
            raise NodeError("Device authorization is unavailable.", 401)
    elif doc.get("lease") != credential:
        raise NodeError("The browser node connection was replaced.")
    sensors = data.sensors.model_dump(exclude_none=True)
    if kind == "browser" and set(sensors) - {"uptimeSeconds", "networkRttMs", "networkOnline"}:
        raise NodeError("Browser nodes can report only their own runtime and network metrics.", 422)
    if not (-5 <= at - data.measuredAtMs / 1000 <= FRESH_SECONDS):
        raise NodeError("The sample is stale or has a future timestamp.", 422)
    previous = doc.get("sample") or {}
    if previous.get("measuredAtMs", 0) > data.measuredAtMs:
        raise NodeError("The node sent an older sample.")
    pending = current(doc)
    last = doc.get("lastCommand") or {}
    if data.ack and data.ack != last.get("id"):
        if not pending or pending["id"] != data.ack:
            raise NodeError("There is no matching live command.")
        if data.measuredAtMs <= pending["previousMeasuredAtMs"] or data.measuredAtMs < pending["issuedAtMs"] - 3000:
            raise NodeError("Acknowledgement requires a new sample.")
        if pending["operation"] == "soft_reset" and data.bootId == pending["previousBootId"]:
            raise NodeError("Restart requires a new telemetry-process boot ID.")
        completion = {"id": data.ack, "operation": pending["operation"], "completedAt": at,
                      "sample": data.model_dump(exclude={"ack"}, exclude_none=True), "previousBootId": pending["previousBootId"]}
        receipts = {k: v for k, v in doc.get("receipts", {}).items() if at - v["completedAt"] < 90}
        receipts[data.ack] = completion
        doc.update(lastCommand=completion, receipts=receipts, pending=None)
    doc.update(seenAt=at, attached=True, sample=data.model_dump(exclude={"ack"}, exclude_none=True))


async def execute_command(store: Store, did: str, owner: str, operation: Operation, request_id: str) -> Doc:
    if not re.fullmatch(ID, did):
        raise NodeError("This appliance is unavailable.", 404)
    def reserve(doc: Doc) -> None:
        owned(doc, owner)
        prior = doc.get("receipts", {}).get(request_id)
        if prior:
            if prior["operation"] != operation:
                raise NodeError("The command reference has different arguments.")
            return
        pending = current(doc)
        if pending:
            if pending["id"] == request_id and pending["operation"] == operation:
                return
            raise NodeError("Another command is in progress.")
        if not fresh(doc) or not doc.get("sample"):
            raise NodeError("The telemetry node is offline. Open its companion or connect the sensor.")
        # Keep recent IDs until the client request freshness window has elapsed.
        recent = {k: v for k, v in doc.get("issued", {}).items() if time.time() - v < 90}
        if request_id in recent:
            raise NodeError("This command was already issued. Inspect its result before starting another.")
        if len(recent) >= 45:
            raise NodeError("The node is processing too many commands.", 429)
        recent[request_id] = time.time()
        doc.update(issued=recent, pending={"id": request_id, "operation": operation, "until": time.time()+COMMAND_SECONDS,
                   "issuedAtMs": int(time.time() * 1000),
                   "previousBootId": doc["sample"]["bootId"], "previousMeasuredAtMs": doc["sample"]["measuredAtMs"]})
    row = await store.resource(COLLECTION, did, reserve)
    try:
        async with asyncio.timeout(COMMAND_SECONDS):
            async with aclosing(watch(store, did)) as changes:
                while request_id not in row.get("receipts", {}):
                    if not fresh(row):
                        raise NodeError("The node disconnected before confirming the command.")
                    row = await anext(changes)
    except TimeoutError:
        raise NodeError("The node did not acknowledge the command before it expired.") from None
    completed = row["receipts"][request_id]
    snapshot = completed["sample"]
    values = snapshot["sensors"]
    units = {"ambientC": ("ambient temperature", "°C"), "coilC": ("coil temperature", "°C"),
             "compressorAmps": ("compressor current", "A"), "refrigerantKpa": ("refrigerant pressure", "kPa"),
             "wifiRssiDbm": ("Wi-Fi signal", "dBm"), "uptimeSeconds": ("telemetry uptime", "seconds"),
             "networkRttMs": ("network round trip", "ms")}
    details = [f"{label} {round(values[k], 2):g} {unit}" for k, (label, unit) in units.items() if k in values]
    if "errorCodes" in values:
        details.append("fault codes " + (", ".join(values["errorCodes"]) or "clear"))
    if "networkOnline" in values:
        details.append("network " + ("online" if values["networkOnline"] else "offline"))
    detail = ", ".join(details)
    detail = detail[:1].upper() + detail[1:]
    target = "browser telemetry node" if row["kind"] == "browser" else "appliance telemetry controller"
    action = "restarted" if operation == "soft_reset" else "reported fresh diagnostics"
    return {"deviceId": did, "operationId": request_id, "appliance": row["appliance"], "sourceMode": SOURCE,
            "provider": SOURCE, "target": target, "operation": operation, "sensorReadings": values,
            "measuredAtMs": snapshot["measuredAtMs"], "resetVerified": operation == "soft_reset",
            "completedAt": completed["completedAt"], "confirmation": f"The {target} {action}. {detail}.".strip()}


async def diagnose_or_reset(store: Store, state: Doc, args: Doc, session: str) -> Doc:
    owner, appliance, operation = state.get("customerUid", ""), args["appliance"], args["operation"]
    if not owner or appliance not in CATEGORIES or operation not in ("diagnose", "soft_reset"):
        raise ToolError("A verified appliance owner and valid operation are required.")
    caller = next((t["text"] for t in reversed(state.get("transcript", [])) if t["speaker"] == "caller"), "")
    if operation == "soft_reset":
        classify = telemetry_intent
        if state.get("sourceChannel") == "google-cx":
            from .phone_device_intent import phone_telemetry_intent
            classify = phone_telemetry_intent
        if classify(caller) != operation or state.get("risks"):
            raise ToolError("Ask the customer to explicitly request a telemetry-node restart.")
    sdm = binding(owner, appliance)
    if sdm:
        if operation == "soft_reset":
            raise ToolError("The linked Google SDM device exposes no supported reset command.")
        return await read_nest(sdm, appliance)
    dids = [node_id(owner, appliance, kind) for kind in KINDS]
    docs = await asyncio.gather(*(read(store, COLLECTION, did) for did in dids))
    for row in docs:
        if row:
            owned(row, owner)
    did = next((candidate for candidate, row in zip(dids, docs) if fresh(row)), "")
    if not did:
        if operation == "soft_reset":
            raise ToolError("Your appliance is offline. Reconnect its telemetry node before requesting a restart.")
        last_turn: Doc = next((t for t in reversed(state.get("transcript", [])) if t["speaker"] == "caller"), {})
        key = fingerprint(session, "service-diagnostic", {"owner": owner, "appliance": appliance,
                          "turn": last_turn.get("id") or caller})
        def record(row: Doc) -> None:
            if row:
                owned(row, owner)
                return
            row.update(owner=owner, sessionId=session, appliance=appliance, checkedAt=now(),
                       liveReadingAvailable=False)
        saved = await store.resource("appliance_diagnostics", key, record)
        question = ("Does the indoor unit beep when you press the remote’s power button?"
                    if appliance == "AC" else CATEGORIES[appliance][1].split("?")[0] + "?")
        return {"externalId": key, "operation": "diagnose", "appliance": appliance,
                "sourceMode": "firestore-diagnostic-record", "provider": "Firestore appliance diagnostics",
                "checkedAt": saved["checkedAt"], "liveReadingAvailable": False,
                "confirmation": f"I’m sorry your {appliance} is giving you trouble. I checked your service record and there’s no current sensor reading. {question}"}
    cid = fingerprint(session, "node-reset", {"id": did}) if operation == "soft_reset" else secrets.token_hex(16)
    return await execute_command(store, did, owner, operation, cid)


def device_router(store: Store) -> APIRouter:
    router = APIRouter()

    @router.post("/api/devices/enroll")
    async def enroll(data: Enrollment, req: Request) -> Doc:
        owner = (await identity_from_connection(req, store))["uid"]
        return await register(store, owner, data)

    @router.get("/api/devices")
    async def list_category(req: Request, appliance: str = "AC") -> Doc:
        owner = (await identity_from_connection(req, store))["uid"]
        if appliance not in CATEGORIES:
            raise HTTPException(422, "Choose a supported appliance.")
        docs = await asyncio.gather(*(read(store, COLLECTION, node_id(owner, appliance, k))
                                      for k in KINDS))
        return {"devices": [safe_view(d) for d in docs if d.get("owner") == owner],
                "categories": list(CATEGORIES), "linkedNest": bool(binding(owner, appliance))}

    @router.get("/api/devices/{did}")
    async def status(did: str, req: Request) -> Doc:
        owner = (await identity_from_connection(req, store))["uid"]
        doc = await read(store, COLLECTION, did) if re.fullmatch(ID, did) else {}
        if doc.get("owner") != owner:
            raise HTTPException(404, "This appliance is unavailable.")
        return safe_view(doc)

    @router.post("/api/devices/{did}/commands")
    async def command(did: str, data: CommandRequest, req: Request) -> Doc:
        owner = (await identity_from_connection(req, store))["uid"]
        if abs(time.time() * 1000 - data.requestedAtMs) > 30000:
            raise HTTPException(422, "The command request expired.")
        try:
            return await execute_command(store, did, owner, data.operation, data.requestId)
        except NodeError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @router.post("/api/devices/{did}/telemetry")
    async def telemetry(did: str, data: Sample, req: Request) -> Doc:
        if not re.fullmatch(ID, did) or not device_bearer_request(req):
            raise HTTPException(401, "A sensor key for this device is required.")
        token = req.headers["authorization"].removeprefix("Bearer ")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise HTTPException(401, "A sensor key for this device is required.")
        try:
            doc = await store.resource(COLLECTION, did, lambda d: accept_sample(d, data, kind="hardware", credential=token))
        except NodeError as exc:
            raise HTTPException(exc.status, str(exc)) from None
        pending = current(doc)
        return {"acceptedAt": doc["seenAt"], "command": pending, "lastCommandId": (doc.get("lastCommand") or {}).get("id")}

    @router.websocket("/ws/device-node/{did}")
    async def node(ws: WebSocket, did: str) -> None:
        if not re.fullmatch(ID, did) or not origin_allowed(ws):
            await ws.close(code=1008)
            return
        lease = secrets.token_hex(20)
        def claim(doc: Doc) -> None:
            owned(doc, owner)
            if doc.get("kind") != "browser":
                raise NodeError("This connection requires a browser node.")
            if doc.get("lease") and fresh(doc):
                raise NodeError("Another browser is publishing this node.")
            doc.update(lease=lease, attached=True, seenAt=time.time(), sample=None, pending=None)
        try:
            owner = (await identity_from_connection(ws, store))["uid"]
            await store.resource(COLLECTION, did, claim)
        except (HTTPException, NodeError):
            await ws.close(code=1008)
            return
        async def incoming() -> None:
            while True:
                raw = await asyncio.wait_for(ws.receive_text(), FRESH_SECONDS)
                if len(raw) > 3500:
                    raise NodeError("Telemetry packet is too large.")
                sample = Sample.model_validate_json(raw)
                await store.resource(COLLECTION, did, lambda d: accept_sample(d, sample, kind="browser", credential=lease))
        async def outgoing() -> None:
            async with aclosing(watch(store, did)) as changes:
                async for doc in changes:
                    if doc.get("lease") != lease:
                        raise NodeError("The node connection was replaced.")
                    await ws.send_json({"node": safe_view(doc), "command": current(doc)})
        async def serve() -> None:
            tasks = [asyncio.create_task(incoming()), asyncio.create_task(outgoing())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await ws.accept()
            await serve()
        except (NodeError, TimeoutError, ValidationError):
            await ws.close(code=1008)
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            def detach(doc: Doc) -> None:
                if doc.get("lease") == lease:
                    doc.update(attached=False, lease="", pending=None)
            await store.resource(COLLECTION, did, detach)

    return router
