"""HTTP sensor ingress, verified Google push, owner controls and device command stream."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing
import json
import re

from fastapi import APIRouter, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from starlette.requests import HTTPConnection

from . import iot_bus, iot_gateway as gateway
from .customer_auth import identity_from_connection, origin_allowed, read, verify_csrf
from .iot_models import Ack, CommandRequest, DeviceId, Enrollment, Telemetry
from .iot_store import DEVICES, load_device
from .service import Desk
from .storage import Doc, FirestoreStore, Store

COMMAND_ACK = re.compile(r"/api/iot/devices/IOT-[0-9a-f]{32}/commands/CMD-[0-9a-f]{40}/ack")


def machine_request(request: Request) -> bool:
    if request.method != "POST" or request.headers.get("origin") or request.headers.get("cookie"):
        return False
    path = request.url.path
    return path in {"/api/iot/telemetry", "/api/iot/pubsub-push"} or bool(COMMAND_ACK.fullmatch(path))


async def bridge_auth(conn: HTTPConnection, store: Store) -> gateway.DeviceAuth:
    if (key := conn.headers.get("x-vylkor-device-key")) is not None:
        return gateway.bridge_check(key)
    identity = await identity_from_connection(conn, store, refresh=True)
    return gateway.bridge_check(None, identity["uid"])


async def snapshots(store: Store, did: str) -> AsyncGenerator[Doc, None]:
    if isinstance(store, FirestoreStore):
        async with aclosing(store._watch(store.client.collection(DEVICES).document(did))) as stream:
            async for batch in stream:
                yield batch[0] if batch else {}
    else:
        previous: Doc | None = None
        while True:
            row = await read(store, DEVICES, did)
            if row != previous:
                previous = row
                yield row
            await asyncio.sleep(.05)


async def device_socket(ws: WebSocket, store: Store, did: str) -> None:
    if (not gateway.DEVICE_PATTERN.fullmatch(did)
            or (ws.headers.get("origin") or not ws.headers.get("x-vylkor-device-key")) and not origin_allowed(ws)):
        await ws.close(code=1008)
        return
    try:
        auth = await bridge_auth(ws, store)
        auth(await load_device(store, did))
        await ws.accept()
        await ws.send_json({"type": "ready", "deviceId": did})
        async with aclosing(snapshots(store, did)) as stream:
            change = asyncio.ensure_future(anext(stream))
            incoming = asyncio.create_task(ws.receive())
            try:
                while True:
                    completed, _ = await asyncio.wait([change, incoming], timeout=20, return_when=asyncio.FIRST_COMPLETED)
                    if incoming in completed:
                        if incoming.result()["type"] == "websocket.disconnect":
                            break
                        await ws.close(code=1003, reason="Use the device HTTP endpoint for telemetry and acknowledgements.")
                        break
                    auth = await bridge_auth(ws, store)
                    if change in completed:
                        current = change.result()
                        auth(current)
                        change = asyncio.ensure_future(anext(stream))
                        if any(c["status"] == "QUEUED" for c in current.get("_commands", {}).values()):
                            commands = await gateway.pending_commands(store, did, auth)
                            if commands:
                                await ws.send_json({"type": "commands", "commands": commands})
                    else:
                        auth(await load_device(store, did))
                        await ws.send_json({"type": "heartbeat"})
            finally:
                change.cancel()
                incoming.cancel()
                await asyncio.gather(change, incoming, return_exceptions=True)
    except HTTPException:
        await ws.close(code=1008)
    except WebSocketDisconnect:
        pass


def iot_router(desk: Desk) -> APIRouter:
    router = APIRouter()
    store = desk.store

    @router.get("/api/iot/devices")
    async def devices(request: Request) -> Doc:
        owner = await identity_from_connection(request, store)
        return {"devices": await gateway.list_devices(store, owner["uid"])}

    @router.post("/api/iot/devices", status_code=201)
    async def pair(data: Enrollment, request: Request) -> Doc:
        return await gateway.enroll(store, await identity_from_connection(request, store), data)

    @router.get("/api/iot/devices/{did}")
    async def status(did: DeviceId, request: Request) -> Doc:
        owner = await identity_from_connection(request, store)
        return await gateway.detail(store, owner["uid"], did)

    @router.post("/api/iot/devices/{did}/rotate-key")
    async def rotate(did: DeviceId, request: Request) -> Doc:
        owner = await identity_from_connection(request, store)
        return await gateway.credential_action(store, owner["uid"], did, "rotate")

    @router.post("/api/iot/devices/{did}/revoke")
    async def revoke(did: DeviceId, request: Request) -> Doc:
        owner = await identity_from_connection(request, store)
        return await gateway.credential_action(store, owner["uid"], did, "revoke")

    @router.delete("/api/iot/devices/{did}")
    async def remove(did: DeviceId, request: Request) -> Doc:
        owner = await identity_from_connection(request, store)
        return await gateway.credential_action(store, owner["uid"], did, "remove")

    @router.post("/api/iot/telemetry")
    async def ingest(data: Telemetry, request: Request) -> Doc:
        return await gateway.ingest(store, await bridge_auth(request, store), data)

    @router.post("/api/iot/devices/{did}/commands", status_code=201)
    async def enqueue(did: DeviceId, data: CommandRequest, request: Request) -> Doc:
        owner = await identity_from_connection(request, store)
        return {"command": await gateway.queue_command(store, owner["uid"], did, data.type,
                                                       data.parameters.model_dump(exclude_none=True), data.requestId)}

    @router.get("/api/iot/devices/{did}/commands/pending")
    async def pending(did: DeviceId, request: Request) -> Doc:
        if not request.headers.get("x-vylkor-device-key") and request.headers.get("sec-fetch-site") != "same-origin":
            verify_csrf(request)
        return {"commands": await gateway.pending_commands(store, did, await bridge_auth(request, store))}

    @router.post("/api/iot/devices/{did}/commands/{cid}/ack")
    async def ack(did: DeviceId, cid: str, data: Ack, request: Request) -> Doc:
        if not re.fullmatch(r"CMD-[0-9a-f]{40}", cid):
            raise HTTPException(404, "Unknown command.")
        return {"command": await gateway.acknowledge(store, did, cid, await bridge_auth(request, store), data)}

    @router.post("/api/iot/pubsub-push", status_code=204)
    async def pubsub_push(request: Request) -> Response:
        await iot_bus.authorize_push(request)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 16000:
                raise HTTPException(413, "Telemetry envelope exceeds the limit.")
            raw.extend(chunk)
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, RecursionError):
            raise HTTPException(400, "Invalid telemetry envelope.") from None
        did, eid, mid = iot_bus.unpack(body)
        await gateway.process_delivery(desk, did, eid, mid)
        return Response(status_code=204)

    @router.websocket("/ws/iot/{did}")
    async def socket(ws: WebSocket, did: str) -> None:
        await device_socket(ws, store, did)

    return router
