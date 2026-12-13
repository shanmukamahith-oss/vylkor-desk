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


def test_empty_transcript_on_admitted_reconnect_does_not_replay_welcome(sockets):
    client, _, call, native, _, _ = sockets
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as first:
        authenticate(first, call)
        first.send_json({"type":"audio_ready"})
        until(first,"ready")
        first.send_json({"type":"ping"})
        until(first,"pong")
        first.close(code=1001)
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as retry:
        authenticate(retry, call)
        retry.send_json({"type":"audio_ready"})
        assert until(retry, "ready")["resumed"] is True
        retry.send_json({"type":"ping"})
        until(retry,"pong")
        retry.send_json({"type":"stop"})
    assert native.send_client_content.await_count == 1


def test_provider_go_away_resumes_on_same_browser_socket_and_admission(sockets):
    from google.genai import types

    client, _, call, native, admit, contexts = sockets
    first_receive = True

    async def rotate():
        nonlocal first_receive
        if first_receive:
            first_receive = False
            yield types.LiveServerMessage(go_away=types.LiveServerGoAway(time_left="10s"),
                                          session_resumption_update=types.LiveServerSessionResumptionUpdate(
                                              resumable=True, new_handle="fresh-test-handle"))
        else:
            await asyncio.Future()

    native.receive = rotate
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as socket:
        authenticate(socket, call)
        socket.send_json({"type":"audio_ready"})
        until(socket,"ready")
        event = until(socket,"provider_resumed")
        assert event["voice"] == "Kore" and event["nativeHandle"] and contexts[-1]["_resumeHandle"] == "fresh-test-handle"
        socket.send_json({"type":"ping"})
        until(socket, "pong")
        socket.send_json({"type":"stop"})
    assert native.send_client_content.await_count == 1
    admit.assert_awaited_once()

def test_provider_context_and_deadline_come_from_the_winning_claim(sockets, monkeypatch):
    import time

    client, desk, call, native, _, contexts = sockets
    claim = desk.claim_voice
    expires = time.time() + 130

    async def previous_worker_finishes(sid, token, **options):
        await desk.store.update(sid, lambda doc: doc.update(_resumeHandle="late-provider-handle", _voiceConnected=True,
                                _voiceLanguage="hi", _voiceDeadline=expires, transcript=[{"speaker":"caller","text":"फ्रिज"}]))
        return await claim(sid, token, **options)

    monkeypatch.setattr(desk, "claim_voice", previous_worker_finishes)
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as socket:
        authenticate(socket, call)
        assert contexts[0]["_resumeHandle"] == "late-provider-handle"
        assert contexts[0]["lockedLanguage"] == "hi"
        assert contexts[0]["recentConversation"] == [{"speaker":"caller","text":"फ्रिज"}]
        socket.send_json({"type":"audio_ready"})
        assert until(socket, "ready")["resumed"]
        socket.send_json({"type":"stop"})
    native.send_client_content.assert_not_awaited()
    assert client.portal.call(desk.store.get,call["id"])["_voiceDeadline"] == expires

async def test_same_reference_announces_each_new_priority_route_once():
    desk = Desk(MemoryStore())
    bridge = voice.Bridge(desk, "session", AsyncMock(), AsyncMock())
    bridge.send_context = AsyncMock()
    case = {"reference":"ESC-TEST", "contactMode":"priority_follow_up", "priority":"urgent"}
    for reason, target, queue in [("TECHNICAL_SPECIALIST", "specialist", "Technical Specialist Priority Desk"),
                                  ("CUSTOMER_REQUEST", "supervisor", "Frontline Escalation Supervisor")]:
        saved = asyncio.get_running_loop().create_future()
        saved.set_result({"escalation":{**case, "reason":reason, "route":queue}, "_priorityTarget":target})
        for _ in range(2):
            await bridge.announce_priority(bridge.turn, saved, target)
    assert bridge.send_context.await_count == 2
    assert '"target": "specialist"' in bridge.send_context.await_args_list[0].args[0]
    assert '"target": "supervisor"' in bridge.send_context.await_args_list[1].args[0]


async def test_ended_customer_leg_stays_closed_while_staff_case_is_open():
    desk = Desk(MemoryStore())
    created = await desk.create(customer_profile=OWNER)
    sid = created["id"]
    doc = await desk.store.update(sid, lambda current: current.update(
        status="escalated", _customerWorkflowEnded=True,
        escalation={"status":"waiting", "callerConnected":True, "reference":"ESC-OPEN"}))
    state = await desk.snapshot(doc)
    assert state["status"] == "escalated" and state["customerCallEnded"]
    assert not await desk.start_voice(sid, created["accessToken"], transport="new-leg", client_key="same-browser")


@pytest.mark.parametrize(("utterance", "expected"), [
    ("Thanks for your safety advice, and goodbye.", True),
    ("Thank you for the maintenance advice. That’s all for today.", True),
    ("Thank you for the cleaning advice.", False),
    ("Thank you for the cleaning advice. Thanks.", False),
    ("Thank you for the cleaning advice. Check my ticket. Goodbye.", False),
    ("Thank you for the cleaning advice. Goodbye, but first book a visit.", False),
    ("Thanks.", True),
])
def test_web_advice_farewell_requires_a_complete_signoff(utterance, expected):
    assert voice.finished_web_caller(utterance) is expected


@pytest.mark.parametrize("utterance", [
    "Goodbye.",
    "Thank you. Goodbye.",
    "Thank you for the cleaning advice. That is all for today. Goodbye.",
])
def test_farewell_last_pcm_then_drain_then_normal_close_before_slow_finalization(sockets, monkeypatch, utterance):
    from google.genai import types

    client, desk, call, native, _, _ = sockets
    tail = b"\x01\x00" * 240
    release_bookkeeping = asyncio.Event()
    original_end = desk.end_voice

    async def slow_end(*args, **kwargs):
        await release_bookkeeping.wait()
        return await original_end(*args, **kwargs)

    async def farewell():
        yield types.LiveServerMessage(server_content=types.LiveServerContent(
            input_transcription=types.Transcription(text=utterance, finished=True),
            model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(data=tail, mime_type="audio/pcm;rate=24000"))]),
            output_transcription=types.Transcription(text="Goodbye."), turn_complete=True))
        await asyncio.Future()

    monkeypatch.setattr(desk, "end_voice", slow_end)
    native.receive = farewell
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as ws:
        ws.send_json({"type":"auth","sessionId":call["id"],"token":call["accessToken"],"lifecycle":1})
        until(ws, "setup_complete")
        ws.send_json({"type":"audio_ready"})
        until(ws, "ready")
        until(ws, "audio_start")
        assert ws.receive_bytes() == tail
        until(ws, "audio_end")
        assert until(ws, "ended")["drain"] is True
        assert not client.portal.call(desk.store.get,call["id"]).get("_customerWorkflowEnded")
        ws.send_json({"type":"playback_drained"})
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 1000
        client.portal.call(release_bookkeeping.set)


def test_rollover_survives_old_request_deadline_with_same_admission_and_native_context(sockets):
    import time

    client, desk, call, native, _, contexts = sockets
    sid = call["id"]
    key = "f" * 32
    deadline = time.time() + 1
    client.portal.call(desk.store.update, sid, lambda d: d.update(_voiceDeadline=deadline))
    # Bound the old request in the test, keeping the deployed 60-second headroom
    # policy. The new request runs after that old absolute cutoff.
    auth = {"type":"auth","sessionId":sid,"token":call["accessToken"],"lifecycle":1,"clientId":key}
    from google.genai import types

    async def with_checkpoint():
        yield types.LiveServerMessage(session_resumption_update=types.LiveServerSessionResumptionUpdate(
            resumable=True, new_handle="previous-vertex-session"))
        await asyncio.Future()

    native.receive = with_checkpoint
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as ws:
        ws.send_json(auth)
        until(ws, "setup_complete")
        ws.send_json({"type":"audio_ready"})
        assert until(ws, "ready")["resumed"] is False
        until(ws, "transport_rollover")
        with pytest.raises(WebSocketDisconnect) as old_closed:
            ws.receive_json()
        assert old_closed.value.code == 1000
    saved = client.portal.call(desk.store.get, sid)
    assert saved["_voiceRollovers"] == 1 and not saved.get("_customerWorkflowEnded")
    assert saved["_voiceDeadline"] > deadline + 800
    time.sleep(max(0, deadline - time.time()) + .01)
    with client.websocket_connect("/ws/voice", headers=ORIGIN) as fresh:
        fresh.send_json(auth)
        until(fresh, "setup_complete")
        fresh.send_json({"type":"audio_ready"})
        assert until(fresh, "ready")["resumed"] is True
        assert contexts[-1]["_resumeHandle"] == "previous-vertex-session"
        fresh.send_json({"type":"ping"})
        until(fresh, "pong")
        fresh.send_json({"type":"stop"})
        with pytest.raises(WebSocketDisconnect) as final:
            fresh.receive_json()
        assert final.value.code == 1000
    native.send_client_content.assert_awaited_once()
