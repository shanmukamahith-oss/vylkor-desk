"""Authenticated human PCM relay. Firestore carries the handshake, never audio."""

import asyncio
import base64
import contextlib
import json
import os
import secrets
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from .customer_auth import identity_from_connection, origin_allowed
from .service import Desk
from .storage import Doc, Store, now

MUTING = "MUTING_FOR_HUMAN"
MUTED = "INACTIVE_HUMAN_CONFERENCE"
WORKER = secrets.token_hex(12)
local_endpoints: dict[str, asyncio.Queue[bytes]] = {}


class LeftConference(Exception):
    pass


def latest(queue: asyncio.Queue[bytes], data: bytes) -> None:
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(data)


class HumanMedia:
    """Same-worker audio stays in memory. Each cross-worker room leases a dedicated topic."""

    def __init__(self, endpoint: str, epoch: str, side: str, store: Store):
        self.endpoint, self.epoch, self.side = endpoint, epoch, side
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=20)
        self.remote: httpx.AsyncClient | None = None
        self.store = store
        self.lane = self.sub = self.topic = ""

    async def lease(self) -> None:
        def claim(pool: Doc) -> None:
            now_s = time.time()
            active = {k: v for k, v in pool.items() if v.get("until", 0) > now_s}
            slot = next((k for k, v in active.items() if v["epoch"] == self.epoch), None)
            if slot is None:
                slot = next((f"{n:02}" for n in range(24) if f"{n:02}" not in active), None)
            if slot is None:
                raise LeftConference
            allocation = active.setdefault(slot, {"epoch": self.epoch})
            if allocation.get(self.side) not in {None, self.endpoint}:
                raise LeftConference
            allocation.update({self.side: self.endpoint, "until": now_s + 360})
            pool.clear()
            pool.update(active)
        pool = await self.store.resource("vylkor_voice_lanes", "pool", claim)
        self.lane = next(k for k, v in pool.items() if v.get(self.side) == self.endpoint)
        prefix = "projects/" + os.environ["GOOGLE_CLOUD_PROJECT"]
        self.topic = prefix + "/topics/vylkor-human-conference-" + self.lane
        self.sub = prefix + "/subscriptions/vylkor-voice-lane-" + self.lane + "-" + self.side

    async def release(self) -> None:
        def leave(pool: Doc) -> None:
            slot = pool.get(self.lane) or {}
            if slot.get("epoch") == self.epoch and slot.get(self.side) == self.endpoint:
                slot.pop(self.side)
                if not slot.get("customer") and not slot.get("operator"):
                    pool.pop(self.lane)
        await self.store.resource("vylkor_voice_lanes", "pool", leave)

    @asynccontextmanager
    async def open(self, cross_worker: bool) -> AsyncIterator[None]:
        local_endpoints[self.endpoint] = self.queue
        try:
            if cross_worker:
                from .cloud_auth import adc_token
                token = await asyncio.to_thread(adc_token)
                self.remote = httpx.AsyncClient(base_url="https://pubsub.googleapis.com/v1/",
                                                headers={"Authorization": "Bearer " + token}, timeout=65)
                await self.lease()
            yield
        finally:
            local_endpoints.pop(self.endpoint, None)
            if self.remote:
                try:
                    if self.lane:
                        await self.release()
                finally:
                    await self.remote.aclose()

    async def publish(self, destination: str, data: bytes, sequence: int) -> None:
        if self.remote:
            res = await self.remote.post(self.topic + ":publish", json={"messages": [{
                "data": base64.b64encode(data).decode("ascii"),
                "attributes": {"destination": destination, "epoch": self.epoch,
                               "side": "operator" if self.side == "customer" else "customer", "sequence": str(sequence),
                               "sent": str(time.time())},
            }]})
            res.raise_for_status()
        elif destination in local_endpoints:
            latest(local_endpoints[destination], data)

    async def pull(self) -> list[Doc]:
        if not self.remote:
            return []
        response = await self.remote.post(self.sub + ":pull", json={"maxMessages": 16})
        response.raise_for_status()
        rows = response.json().get("receivedMessages", [])
        if rows:
            ack = await self.remote.post(self.sub + ":acknowledge", json={"ackIds": [r["ackId"] for r in rows]})
            ack.raise_for_status()
        messages = [row["message"] for row in rows if row["message"]["attributes"].get("destination") == self.endpoint
                    and row["message"]["attributes"].get("epoch") == self.epoch]
        return sorted(messages, key=lambda m: int(m["attributes"]["sequence"]))

    async def verify_peer(self, destination: str) -> None:
        if not self.remote:
            return
        # Both authenticated legs exchange an inaudible control marker on the real
        # topic before their browsers are told to transmit. No customer PCM enters
        # the relay during a permission failure or cold subscription startup.
        async with asyncio.timeout(25):
            await self.publish(destination, b"ready", -1)
            while True:
                for m in await self.pull():
                    if m["attributes"]["sequence"] == "-1" and base64.b64decode(m["data"]) == b"ready":
                        return

    async def listen(self, ws: WebSocket) -> None:
        seq = -1
        while True:
            if not self.remote:
                await ws.send_bytes(await self.queue.get())
                continue
            for message in await self.pull():
                meta = message["attributes"]
                index = int(meta["sequence"])
                if index > seq and time.time() - float(meta["sent"]) < 2:
                    await ws.send_bytes(base64.b64decode(message["data"], validate=True))
                    seq = index


async def until_peer(desk: Desk, sid: str, epoch: str, key: str) -> Doc:
    async with asyncio.timeout(45):
        async with contextlib.aclosing(desk.store.listen(sid)) as changes:
            async for doc in changes:
                room = doc.get("_human") or {}
                if room.get("epoch") != epoch or doc["status"] in {"resolved", "completed"}:
                    raise LeftConference
                if room.get(key):
                    return room
    raise LeftConference


async def first(*work: Awaitable[Any]) -> None:
    tasks = [asyncio.ensure_future(w) for w in work]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def relay(desk: Desk, ws: WebSocket, sid: str, room: Doc, media: HumanMedia, peer: str, identity: Doc | None = None) -> None:
    epoch = room["epoch"]
    await ws.send_json({"type": "conference_ready", "message": "Live with a human · AI muted"})
    outgoing: asyncio.Queue[bytes] = asyncio.Queue(maxsize=20)
    async def receive() -> None:
        while True:
            packet = await ws.receive()
            if packet["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(packet.get("code", 1001))
            if (raw := packet.get("bytes")) is not None:
                if len(raw) > 6400 or len(raw) % 2 or not raw:
                    raise LeftConference
                latest(outgoing, raw)
            else:
                text = packet.get("text", "")
                if len(text) > 4096:
                    raise LeftConference
                event = json.loads(text)
                if event.get("type") == "ping":
                    await ws.send_json({"type": "pong"})
                elif event.get("type") == "stop":
                    raise LeftConference
    async def send() -> None:
        seq = 0
        while True:
            data = bytearray(await outgoing.get())
            if media.remote:
                await asyncio.sleep(.060)
                while not outgoing.empty() and len(data) < 6400:
                    data.extend(outgoing.get_nowait())
            await media.publish(peer, bytes(data), seq)
            seq += 1
    async def monitor() -> None:
        async with contextlib.aclosing(desk.store.listen(sid)) as changes:
            async for doc in changes:
                state = doc.get("_human") or {}
                if doc["status"] in {"resolved", "completed"}:
                    await ws.send_json({"type": "ended", "message": "The operator closed this service call."})
                    raise LeftConference
                if state.get("epoch") != epoch or not state.get("operator") or not state.get("customer"):
                    return
    async def heartbeat() -> None:
        from .supervisor import can_handle
        while True:
            await asyncio.sleep(15)
            if identity:
                # Re-read the cookie session and current staff membership. An open
                # microphone must not outlive staff removal or a revoked login.
                ws.state.customer_identity = None
                current = await identity_from_connection(ws, desk.store)
                doc = await desk.store.get(sid)
                if current["uid"] != identity["uid"] or not can_handle(current, doc.get("escalation") or {}):
                    raise LeftConference
            def refresh(doc: Doc) -> None:
                state = doc.get("_human") or {}
                if state.get("epoch") != epoch:
                    raise LeftConference
                state[media.side + "Until"] = time.time() + 40
                if media.side == "customer":
                    doc["_voiceLeaseUntil"] = time.time() + 40
            await desk.store.update(sid, refresh)
    await first(receive(), send(), media.listen(ws), monitor(), heartbeat())


async def customer_conference(desk: Desk, ws: WebSocket, sid: str) -> None:
    while True:
        await ws.send_json({"type": "human_waiting", "message": "Waiting for the human operator. AI muted."})
        def attached(doc: Doc) -> None:
            if doc.get("escalation") and doc["status"] in {"escalated", "supervisor"}:
                doc["escalation"]["callerConnected"] = True
        await desk.store.update(sid, attached)
        room: Doc = {}
        async def wait_operator() -> None:
            nonlocal room
            async with contextlib.aclosing(desk.store.listen(sid)) as changes:
                async for doc in changes:
                    if doc["status"] in {"resolved", "completed"}:
                        await ws.send_json({"type": "ended", "message": "The service call has ended."})
                        raise LeftConference
                    current = doc.get("_human") or {}
                    if current.get("operator") and current.get("operatorUntil", 0) > time.time():
                        room = current
                        return
        async def wait_control() -> None:
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    raise WebSocketDisconnect(message.get("code", 1001))
                if raw := message.get("text"):
                    if len(raw) > 4096:
                        raise LeftConference
                    event = json.loads(raw)
                    if event.get("type") == "stop":
                        raise LeftConference
                    if event.get("type") == "ping":
                        await ws.send_json({"type": "pong"})
        await first(wait_operator(), wait_control())
        await customer_leg(desk, ws, sid, room)


async def customer_leg(desk: Desk, ws: WebSocket, sid: str, room: Doc) -> None:
    epoch, endpoint = room["epoch"], secrets.token_hex(12)
    await ws.send_json({"type": "conference_pending", "message": "Connecting to the human operator. AI muted."})
    # An already-running browser may have a short tail of 20-ms uplink frames.
    # Discard them until the browser confirms it flushed playback and disabled AI input.
    async with asyncio.timeout(10):
        while True:
            packet = await ws.receive()
            if packet["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(packet.get("code", 1001))
            if packet.get("text"):
                if len(packet["text"]) > 4096:
                    raise LeftConference
                event = json.loads(packet["text"])
                if event.get("type") == "human_ready":
                    break
                if event.get("type") == "stop":
                    raise LeftConference
    media = HumanMedia(endpoint, epoch, "customer", desk.store)
    try:
        async with media.open(room["operatorWorker"] != WORKER):
            def muted(doc: Doc) -> None:
                current = doc.get("_human") or {}
                if current.get("epoch") != epoch or not current.get("operator"):
                    raise LeftConference
                current.update(customer=endpoint, customerWorker=WORKER, customerUntil=time.time() + 45, linked=False)
                doc.update(agent_state=MUTED, status="supervisor")
                doc["escalation"].update(status="accepted", callerConnected=True, updatedAt=now())
            await desk.store.update(sid, muted)
            await media.verify_peer(room["operator"])
            ready = await until_peer(desk, sid, epoch, "linked")
            await relay(desk, ws, sid, ready, media, room["operator"])
    finally:
        await leave(desk, sid, epoch, "customer", endpoint)


async def leave(desk: Desk, sid: str, epoch: str, side: str, endpoint: str) -> None:
    def departed(doc: Doc) -> None:
        room = doc.get("_human") or {}
        if room.get("epoch") == epoch and room.get(side) == endpoint:
            room.update(linked=False)
            room.pop(side, None)
            if side == "customer" and doc.get("escalation"):
                doc["escalation"].update(callerConnected=False, updatedAt=now())
    await desk.store.update(sid, departed)


def conference_router(desk: Desk) -> APIRouter:
    router = APIRouter()
    @router.websocket("/ws/conference/{sid}")
    async def operator(ws: WebSocket, sid: str) -> None:
        from .supervisor import can_handle
        from .voice import _small_json
        epoch, endpoint = secrets.token_hex(12), secrets.token_hex(12)
        claimed = False
        try:
            if len(sid) != 32 or not origin_allowed(ws):
                raise HTTPException(403)
            identity = await identity_from_connection(ws, desk.store)
            def eligible(doc: Doc) -> bool:
                case = doc.get("escalation") or {}
                return bool(case and case.get("callerConnected", True) and doc.get("_voiceClaim")
                            and doc.get("sourceChannel") != "google-cx" and doc["status"] in {"escalated", "supervisor"}
                            and can_handle(identity, case))
            if not eligible(await desk.store.get(sid)):
                raise HTTPException(403)
            await ws.accept()
            if (await _small_json(ws)).get("type") != "operator_ready":
                raise LeftConference
            def claim(doc: Doc) -> None:
                old = doc.get("_human") or {}
                if not eligible(doc) or (old.get("operator") and old.get("operatorUntil", 0) > time.time()):
                    raise LeftConference
                doc["_human"] = {"epoch": epoch, "operator": endpoint, "operatorWorker": WORKER,
                                 "operatorUid": identity["uid"], "operatorUntil": time.time() + 50}
                doc["agent_state"] = MUTING
            await desk.store.update(sid, claim)
            claimed = True
            await ws.send_json({"type": "conference_pending", "message": "Waiting for customer audio."})
            room = await until_peer(desk, sid, epoch, "customer")
            media = HumanMedia(endpoint, epoch, "operator", desk.store)
            async with media.open(room["customerWorker"] != WORKER):
                await media.verify_peer(room["customer"])
                def connected(doc: Doc) -> None:
                    state = doc.get("_human") or {}
                    if state.get("epoch") != epoch or not state.get("customer") or doc["agent_state"] != MUTED:
                        raise LeftConference
                    state["linked"] = True
                await desk.store.update(sid, connected)
                await relay(desk, ws, sid, room, media, room["customer"], identity)
        except (HTTPException, KeyError):
            with contextlib.suppress(Exception):
                await ws.close(code=1008)
        except (WebSocketDisconnect, LeftConference, TimeoutError, ValueError, httpx.HTTPError, RuntimeError):
            pass
        finally:
            if claimed:
                await leave(desk, sid, epoch, "operator", endpoint)
            with contextlib.suppress(Exception):
                await ws.close()
    return router
