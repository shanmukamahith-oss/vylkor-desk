import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import voice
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


def test_staff_audio_endpoint_is_unavailable(sockets):
    client, _, call, _, _, _ = sockets
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/conference/" + call["id"], headers=ORIGIN):
            pytest.fail("Removed staff audio endpoint accepted a connection")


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
    assert voice.phrases.language("AUTO", "the compressor is off but the display is on", "hi") == "hi"
    assert voice.phrases.language("HINDI", "please switch to English", "te") == "en"
    assert voice.phrases.language("TAMIL", "AC 123", "ta") == "ta"
    assert list(voice.OPTIONS) == list("1234567")


async def test_direct_callback_executes_on_the_original_request_without_a_proposal(monkeypatch):
    from backend import callbacks
    from datetime import datetime, timedelta
    desk = Desk(MemoryStore())
    sess = await desk.create(customer_profile=OWNER)
    sid = sess["id"]
    bridge = voice.Bridge(desk, sid, AsyncMock(), AsyncMock())
    spoken = "My refrigerator stopped cooling. Please call me after two minutes."
    turn = bridge.next_turn()
    turn.text = spoken
    await desk.store.resource("users", OWNER["uid"], lambda row: row.update(**OWNER, phone="+12025550101"))
    hook = AsyncMock(side_effect=lambda store, customer, body, **kw:
                     {"id":"callback-id", "slot":body.slot, "calendarUrl":"https://calendar.google.com/example", "emailSent":False})
    monkeypatch.setattr(callbacks, "schedule", hook)
    result = await bridge.operation(turn, "schedule_callback", {}, "request-one")
    stored = await desk.store.get(sid)
    requested_at = datetime.fromisoformat(stored["transcript"][-1]["time"])
    slot = datetime.fromisoformat(hook.await_args.args[2].slot)
    assert abs((slot - requested_at - timedelta(minutes=2)).total_seconds()) < 1.1
    assert result["externalId"] == "callback-id" and result["success"]
    assert not any(r["speaker"] == "agent" for r in stored["transcript"])
    assert "_callbackOffer" not in stored
    hook.assert_awaited_once()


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
