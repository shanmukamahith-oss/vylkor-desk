import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import conference, voice
from backend.service import Desk
from backend.storage import MemoryStore


ORIGIN = {"Origin": "http://testserver"}
OWNER = {"uid": "customer-1", "name": "Customer", "email": "user@example.test"}
STAFF = {"uid": "operator-1", "role": "supervisor", "email": "staff@example.test"}


def until(ws, kind):
    for _ in range(25):
        event = ws.receive_json()
        if event["type"] == kind:
            return event
    raise AssertionError(f"Missing {kind} control")


class Native:
    def __init__(self):
        self.send_client_content = AsyncMock()
        self.send_realtime_input = AsyncMock()
        self.close = AsyncMock()
        self.send_tool_response = AsyncMock()

    async def receive(self):
        await asyncio.Future()
        yield


@pytest.fixture
def sockets(monkeypatch):
    desk = Desk(MemoryStore())
    call = asyncio.run(desk.create(customer_profile=OWNER))
    server = FastAPI()
    server.include_router(voice.make_voice_router(desk))
    native = Native()
    admit = AsyncMock(wraps=voice.reserve_customer_call)
    contexts = []
    @asynccontextmanager
    async def connect(dialect, context):
        contexts.append(context)
        yield native
    monkeypatch.setattr(voice, "identity_from_connection", AsyncMock(return_value=OWNER))
    monkeypatch.setattr(conference, "identity_from_connection", AsyncMock(return_value=STAFF))
    monkeypatch.setattr(voice, "voice_configured", lambda: True)
    monkeypatch.setattr(voice, "reserve_customer_call", admit)
    monkeypatch.setattr(voice, "_connect_gemini", connect)
    with TestClient(server) as client:
        yield client, desk, call, native, admit, contexts


def authenticate(ws, call):
    ws.send_json({"type": "auth", "sessionId": call["id"], "token": call["accessToken"], "audioHandshake": 1})
    until(ws, "setup_complete")


def test_failed_media_setup_releases_claim_without_charging(sockets):
    client, desk, call, _, admit, _ = sockets
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as ws:
        authenticate(ws, call)
        ws.send_json({"type": "stop"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    doc = client.portal.call(desk.store.get, call["id"])
    assert doc["status"] == "ready" and not doc.get("_voiceClaim")
    admit.assert_not_awaited()
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as ws:
        authenticate(ws, call)
        ws.send_json({"type": "audio_ready"})
        until(ws, "ready")
        ws.send_json({"type": "stop"})
    admit.assert_awaited_once()
    assert admit.await_args.args == (desk.store, call["id"])


def test_both_directions_after_ai_closed_and_customer_mute_ack(sockets):
    client, desk, call, native, _, _ = sockets
    sid = call["id"]
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as caller:
        authenticate(caller, call)
        caller.send_json({"type": "audio_ready"})
        until(caller, "ready")
        def route(doc):
            doc.update(status="escalated", escalation={"reference": "ESC-1234567890AB", "status": "waiting",
                       "reason": "TECHNICAL_SPECIALIST", "callerConnected": True, "createdAt": doc["createdAt"],
                       "route": "Technical Specialist", "dispatches": []})
        client.portal.call(desk.store.update, sid, route)
        with client.websocket_connect("/ws/conference/" + sid, headers=ORIGIN) as operator:
            operator.send_json({"type": "operator_ready"})
            until(operator, "conference_pending")
            until(caller, "conference_pending")
            native.close.assert_awaited()
            assert client.portal.call(desk.store.get, sid)["agent_state"] == conference.MUTING
            caller.send_bytes(b"\x60\x01" * 320)  # stale uplink before mute ACK
            caller.send_json({"type": "human_ready"})
            until(caller, "conference_ready")
            until(operator, "conference_ready")
            assert client.portal.call(desk.store.get, sid)["agent_state"] == conference.MUTED
            native.send_realtime_input.reset_mock()
            a, b = b"\x20\x01" * 320, b"\x61\x03" * 320
            caller.send_bytes(a)
            assert operator.receive_bytes() == a
            operator.send_bytes(b)
            assert caller.receive_bytes() == b
            native.send_realtime_input.assert_not_awaited()
            operator.send_json({"type": "stop"})
        caller.send_json({"type": "stop"})


def test_expired_ai_allowance_rejoins_waiting_human_without_model_or_charge(sockets):
    client, desk, call, native, admit, contexts = sockets
    sid = call["id"]
    def exhausted(doc):
        doc.update(status="escalated", _voiceConnected=True, _voiceDeadline=1,
                   escalation={"reference":"ESC-0123456789AB", "sessionId":sid, "customerUid":OWNER["uid"],
                               "route":"Technical Specialist", "reason":"TECHNICAL_SPECIALIST",
                               "status":"waiting", "callerConnected":False, "updatedAt":doc["createdAt"]})
    client.portal.call(desk.store.update, sid, exhausted)
    call = client.portal.call(desk.rejoin, "ESC-0123456789AB", OWNER["uid"])
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as ws:
        ws.send_json({"type":"auth", "sessionId":sid, "token":call["accessToken"], "audioHandshake":1})
        until(ws, "human_waiting")
        ws.send_json({"type":"ping"})
        until(ws, "pong")
        assert client.portal.call(desk.store.get, sid)["_voiceDeadline"] == 1
        assert not contexts
        admit.assert_not_awaited()
        native.send_realtime_input.assert_not_awaited()
        ws.send_json({"type":"stop"})


def test_unrouted_case_rejects_staff_and_customer(sockets):
    client, _, call, *_ = sockets
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/conference/" + call["id"], headers=ORIGIN):
            pass


def test_transient_browser_drop_rejoins_saved_context_without_duplicate_greeting(sockets):
    client, desk, call, native, _, contexts = sockets
    sid = call["id"]
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as ws:
        authenticate(ws, call)
        ws.send_json({"type": "audio_ready"})
        until(ws, "ready")
        def checkpoint(doc):
            doc["_resumeHandle"] = "fixture-provider-handle"
            doc["transcript"].append({"id": "example", "speaker": "agent", "time": doc["createdAt"], "text": "Hello."})
        client.portal.call(desk.store.update, sid, checkpoint)
        ws.close(code=1001)
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as resumed:
        authenticate(resumed, call)
        resumed.send_json({"type": "audio_ready"})
        assert until(resumed, "ready")["resumed"] is True
        assert contexts[-1]["_resumeHandle"] == "fixture-provider-handle"
        assert contexts[-1]["recentConversation"][-1]["text"] == "Hello."
        native.send_client_content.assert_awaited_once()
        resumed.send_json({"type": "stop"})


def test_language_switch_sticks_through_identifiers_and_repeat_menu():
    lang = voice.phrases.language("ENGLISH", "हिंदी में बोलिए")
    assert lang == "hi"
    assert voice.phrases.language("ENGLISH", "AC 123", lang) == "hi"
    assert voice.phrases.language("HINDI", "తెలుగులో మాట్లాడండి", lang) == "te"
    assert voice.phrases.language("HINDI", "please switch to English", "te") == "en"
    assert not voice.phrases.in_language("ठीक है। Your booking is confirmed.", "hi")
    for lang in ("hi", "te", "ta", "kn", "ml"):
        assert voice.phrases.in_language(voice.phrases.MENU[lang]["7"], lang)


async def test_callback_requires_a_delivered_proposal_and_fresh_customer_yes(monkeypatch):
    from datetime import datetime, timedelta, UTC
    from backend import callbacks
    desk = Desk(MemoryStore())
    sess = await desk.create(customer_profile=OWNER)
    sid = sess["id"]
    bridge = voice.Bridge(desk, sid, AsyncMock(), AsyncMock())
    bridge.turn = 1
    bridge.caller = "Please call me back about my refrigerator."
    hook = AsyncMock(return_value={"id": "callback-id", "calendarUrl": "https://calendar.google.test/callback"})
    monkeypatch.setattr(callbacks, "create_for_voice", hook)
    args = {"slot": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
            "appliance": "refrigerator", "issue": "stops cooling", "language": "ENGLISH"}
    proposal = await bridge.callback_tool(args)
    assert proposal["requiresConfirmation"]
    hook.assert_not_awaited()
    await desk.start_voice(sid, sess["accessToken"])
    await desk.agent_text(sid, proposal["confirmation"])
    bridge.turn += 1
    bridge.caller = "Yes, please."
    result = await bridge.callback_tool(args)
    assert result["externalId"] == "callback-id"
    hook.assert_awaited_once()
    assert "_callbackOffer" not in await desk.store.get(sid)


async def test_budget_preflight_and_resumption_are_read_only(monkeypatch):
    from fastapi import HTTPException
    from unittest.mock import MagicMock
    from backend import connectivity
    from backend.storage import FirestoreStore
    store = MagicMock(spec=FirestoreStore)
    store.client = MagicMock()
    store.sessions = MagicMock()
    usage = store.client.collection.return_value.document.return_value
    session = store.sessions.document.return_value
    usage.get.return_value.to_dict.return_value = {"started": 23}
    state = {"id": "test", "_voiceClaim": "lease"}
    session.get.return_value.to_dict.side_effect = lambda: dict(state)
    txn = store.client.transaction.return_value
    txn.update.side_effect = lambda ref, fields: state.update(fields) if ref is session else None
    from google.cloud import firestore
    monkeypatch.setattr(firestore, "transactional", lambda fn: fn)
    await connectivity.reserve_customer_call(store, check_only=True)
    txn.set.assert_not_called()
    await connectivity.reserve_customer_call(store, "test", lease="lease", deadline=1800)
    assert txn.set.call_count == 1 and state["_voiceConnected"] is True
    usage.get.return_value.to_dict.return_value = {"started": 24}
    await connectivity.reserve_customer_call(store, "test", lease="lease", deadline=1900)
    assert txn.set.call_count == 1 and state["_voiceDeadline"] == 1800
    with pytest.raises(HTTPException) as err:
        await connectivity.reserve_customer_call(store, check_only=True)
    assert err.value.status_code == 429


async def test_cross_worker_rooms_lease_isolated_topics_and_reclaim_both_legs(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "unit-fixture")
    store = MemoryStore()
    a = conference.HumanMedia("customer-a", "room-a", "customer", store)
    b = conference.HumanMedia("operator-a", "room-a", "operator", store)
    other = conference.HumanMedia("operator-b", "room-b", "operator", store)
    await asyncio.gather(a.lease(), b.lease(), other.lease())
    assert a.topic == b.topic != other.topic
    assert a.sub != b.sub
    assert a.sub.endswith("-customer") and b.sub.endswith("-operator")
    await a.release()
    assert b.lane in store.resources[("vylkor_voice_lanes", "pool")]
    await b.release()
    await other.release()
    assert store.resources[("vylkor_voice_lanes", "pool")] == {}


async def test_old_epoch_pcm_never_reaches_a_reused_lane(monkeypatch):
    import base64
    import time
    from unittest.mock import MagicMock
    media = conference.HumanMedia("correct-endpoint", "fresh-epoch", "customer", MemoryStore())
    media.remote = AsyncMock()
    def entry(ack, endpoint, epoch, seq, data):
        return {"ackId": ack, "message": {"attributes": {"destination": endpoint, "epoch": epoch,
                "sent": str(time.time()), "sequence": str(seq)}, "data": base64.b64encode(data).decode()}}
    rows = [entry("a", "old", "fresh-epoch", 99, b"old"), entry("b", "correct-endpoint", "old-room", 100, b"stale"),
            entry("c", "correct-endpoint", "fresh-epoch", 0, b"current")]
    response = MagicMock()
    response.json.return_value = {"receivedMessages": rows}
    media.remote.post.side_effect = [response, MagicMock(), asyncio.CancelledError()]
    capture = AsyncMock()
    with pytest.raises(asyncio.CancelledError):
        await media.listen(capture)
    capture.send_bytes.assert_awaited_once_with(b"current")
    assert set(media.remote.post.await_args_list[1].kwargs["json"]["ackIds"]) == {"a", "b", "c"}
