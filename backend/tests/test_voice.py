import asyncio
import audioop
import base64
import json
import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock
from xml.etree import ElementTree as ET

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.genai import live as genai_live
from google.genai import types
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from backend import voice
from backend.service import Desk
from backend.storage import MemoryStore


@pytest.fixture
def desk():
    return Desk(MemoryStore())


@pytest.fixture
def client(desk, monkeypatch):
    for var in ("GEMINI_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "TWILIO_AUTH_TOKEN",
                "TWILIO_ACCOUNT_SID", "PUBLIC_BASE_URL", "TWILIO_ALLOWED_CALLERS"):
        monkeypatch.delenv(var, raising=False)
    app = FastAPI()
    app.include_router(voice.make_voice_router(desk))
    with TestClient(app) as test_client:
        yield test_client


def content(**fields):
    return types.LiveServerMessage(server_content=types.LiveServerContent(**fields))


def model_audio():
    return content(model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(
        data=b"\x10\x00" * 480, mime_type="audio/pcm;rate=24000"))]))


class FixtureLive:
    def __init__(self, response):
        self.pending = asyncio.Queue()
        self.inbound = []
        self.response = response

    async def send_realtime_input(self, **kwargs):
        self.inbound.append(kwargs)
        if "activity_end" in kwargs:
            for msg in self.response:
                await self.pending.put(msg)

    async def receive(self):
        while True:
            msg = await self.pending.get()
            yield msg
            if msg.server_content and msg.server_content.turn_complete:
                return

    async def send_tool_response(self, **kwargs):
        self.inbound.append(kwargs)
        for response in kwargs.get("function_responses", []):
            if "confirmation" in response.response:
                await self.pending.put(model_audio())
                await self.pending.put(content(output_transcription=types.Transcription(text=response.response["confirmation"])))
                await self.pending.put(content(turn_complete=True))

    async def close(self):
        pass


def install_live(monkeypatch, *messages):
    fake = FixtureLive(messages)

    @asynccontextmanager
    async def connect(_dialect):
        yield fake

    monkeypatch.setenv("GEMINI_API_KEY", "fixture-value")
    monkeypatch.setattr(voice, "_connect_gemini", connect)
    return fake


def browser_auth(ws, snapshot):
    ws.send_json({"type": "auth", "sessionId": snapshot["id"], "token": snapshot["accessToken"]})


def test_access_offline_and_wrong_mode(client, desk):
    live = asyncio.run(desk.create(live=True))
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_json({"type": "auth", "sessionId": live["id"], "token": "wrong"})
        assert "denied" in ws.receive_json()["message"]
    with client.websocket_connect("/ws/voice") as ws:
        browser_auth(ws, asyncio.run(desk.create()))
        assert "new live" in ws.receive_json()["message"]
    with client.websocket_connect("/ws/voice") as ws:
        browser_auth(ws, live)
        assert "unconfigured" in ws.receive_json()["message"]
    assert asyncio.run(desk.get(live["id"]))["status"] == "ready"


def test_browser_pcm_transcript_action_and_actual_latency(client, desk, monkeypatch):
    # Exercise production reservations, receipts and readback with a fixture sensor.
    monkeypatch.setattr(desk, "_run_provider", AsyncMock(return_value={
        "name": "check_appliance_sensors", "mode": "live", "success": True, "status": "success",
        "externalId": "fixture-sensor", "timestamp": "2026-12-06T00:00:00Z", "data": {"temperatureC": 22},
        "confirmation": "Sensor fixture-sensor reports 22 degrees.",
    }))
    tool = types.FunctionCall(id="fixture-tool-1", name="check_appliance_sensors", args={"appliance": "AC"})
    fake = install_live(monkeypatch,
                        content(input_transcription=types.Transcription(text="Check my AC", finished=True)),
                        types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[tool])),
                        content(turn_complete=True))
    session = asyncio.run(desk.create(live=True))
    with client.websocket_connect("/ws/voice") as ws:
        browser_auth(ws, session)
        assert ws.receive_json()["type"] == "ready"
        with client.websocket_connect("/ws/voice") as second:
            browser_auth(second, session)
            assert second.receive_json()["type"] == "error"
        ws.send_bytes(b"\x00\x08" * 320)
        ws.send_json({"type": "end_input"})
        start, complete = ws.receive_json(), ws.receive_json()
        assert (start["type"], start["callId"], start["name"], start["status"]) == (
            "tool_started", "fixture-tool-1", "check_appliance_sensors", "running")
        assert (complete["type"], complete["callId"], complete["externalId"], complete["status"]) == (
            "tool_completed", "fixture-tool-1", "fixture-sensor", "success")
        assert start["timestamp"] <= complete["timestamp"]
        assert ws.receive_json() == {"type": "audio_start", "source": "gemini-native",
                                     "text": "Sensor fixture-sensor reports 22 degrees.", "bytes": 960}
        assert len(ws.receive_bytes()) == 960
        latency = ws.receive_json()
        assert latency["type"] == "latency" and 0 <= latency["ms"] < 5000
        ws.send_json({"type": "stop"})
        assert ws.receive()["type"] == "websocket.close"
    snapshot = asyncio.run(desk.get(session["id"]))
    assert snapshot["latencyMs"] == latency["ms"]
    assert snapshot["status"] == "completed"
    assert snapshot["actions"][0]["tool"] == "check_appliance_sensors"
    assert snapshot["actions"][0]["status"] == "Verified"
    assert snapshot["transcript"][0]["text"] == "Check my AC"
    assert snapshot["transcript"][-1]["text"] == snapshot["actions"][0]["payload"]["result"]["confirmation"]
    assert any("function_responses" in entry for entry in fake.inbound)


@pytest.mark.asyncio
async def test_progressive_policy_before_model_actions_and_playback(desk):
    snap = await desk.create(live=True)
    await desk.start_voice(snap["id"])
    live, channel = AsyncMock(), AsyncMock()
    bridge = voice.Bridge(desk, snap["id"], channel, live)
    bridge.turn = 1
    await bridge.handle(content(input_transcription=types.Transcription(text="I need a refund of ", finished=False)))
    call = types.FunctionCall(name="soft_reset_appliance", id="unsafe", args={"appliance": "AC"})
    await bridge.tool_calls([call])
    response = live.send_tool_response.await_args.kwargs["function_responses"][0]
    assert "error" in response.response
    await bridge.handle(content(input_transcription=types.Transcription(text="6500 rupees", finished=True)))
    assert bridge.standby and not bridge.closed
    report = await desk.get(snap["id"])
    assert report["status"] == "escalated"
    assert all(a["tool"] == "escalate_to_supervisor" for a in report["actions"])
    callers = [t for t in report["transcript"] if t["speaker"]=="caller"]
    assert len(callers) == 1 and "6500" in callers[0]["text"]
    for task in list(bridge.jobs): task.cancel()
    await asyncio.gather(*list(bridge.jobs), return_exceptions=True)


@pytest.mark.asyncio
async def test_local_and_provider_barge_in_clear_once(desk):
    snap = await desk.create(live=True)
    await desk.start_voice(snap["id"])
    channel, live = AsyncMock(), AsyncMock()
    bridge = voice.Bridge(desk, snap["id"], channel, live)
    bridge.playing = True
    bridge.queued_until = time.monotonic() + 2
    await bridge.audio_in(b"\x00\x08" * 320)
    assert bridge.speaking and not bridge.playing
    await bridge.handle(model_audio())
    channel.output.assert_not_awaited()
    await bridge.handle(content(interrupted=True))
    await bridge.handle(content(turn_complete=True))
    assert (await desk.get(snap["id"]))["interruptions"] == 1
    channel.control.assert_awaited_once_with("clear")
    await bridge.end_input()
    await bridge.handle(model_audio())
    channel.output.assert_not_awaited()
    await bridge.handle(content(output_transcription=types.Transcription(text="Hello!"), turn_complete=True))
    await asyncio.gather(*list(bridge.jobs))
    channel.output.assert_awaited_once()
    assert [next(iter(c.kwargs)) for c in live.send_realtime_input.await_args_list] == [
        "activity_start", "audio", "activity_end"]


@pytest.mark.asyncio
async def test_measures_from_last_voiced_frame_including_vad_silence(monkeypatch):
    service, channel, live = AsyncMock(), AsyncMock(), AsyncMock()
    bridge = voice.Bridge(service, "call", channel, live)
    await bridge.audio_in(b"\x00\x08" * 320)
    service.get.return_value = {"status": "active"}
    for _ in range(12):
        await bridge.audio_in(bytes(640))
    assert not bridge.speaking and bridge.awaiting_audio
    bridge.last_voiced = time.monotonic() - 0.31
    await bridge.handle(model_audio())
    await bridge.handle(model_audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="Hello!"), turn_complete=True))
    await asyncio.gather(*list(bridge.jobs))
    samples = service.latency.await_args_list
    assert len(samples) == 1 and 309 <= samples[0].args[1] < 450


def test_twilio_disabled_and_signed_twiml(client, monkeypatch):
    assert client.post("/api/twilio/voice", data={"CallSid": "test"}).status_code == 503
    origin, secret, account = "https://vylkor.example", "fixture-local", "ACfixture"
    for k, v in {"PUBLIC_BASE_URL": origin, "TWILIO_ACCOUNT_SID": account, "TWILIO_AUTH_TOKEN": secret,
                 "TWILIO_ALLOWED_CALLERS": "+919000000000", "GEMINI_API_KEY": "fixture"}.items():
        monkeypatch.setenv(k, v)
    url = origin + "/api/twilio/voice"
    form = {"CallSid": "CAfixture", "AccountSid": account, "From": "+919000000001"}
    sign = RequestValidator(secret).compute_signature
    assert client.post("/api/twilio/voice", data=form).status_code == 403
    def post():
        return client.post("/api/twilio/voice", data=form, headers={"X-Twilio-Signature": sign(url, form)})
    assert ET.fromstring(post().content).find("Reject") is not None
    form["From"] = "+919000000000"
    root = ET.fromstring(post().content)
    stream = root.find("Connect/Stream")
    assert stream is not None and stream.get("url") == "wss://vylkor.example/ws/twilio"
    assert {v.get("name") for v in stream.findall("Parameter")} == {"session", "access", "call"}
    assert root.findtext("Redirect").startswith(url + "?phase=after")
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/twilio"):
            pass


def test_signed_twilio_audio_and_handoff(client, desk, monkeypatch):
    monkeypatch.setattr(voice, "_trusted_pcm", lambda text: b"\x10\x00" * 480)
    origin, secret, account = "https://vylkor.example", "fixture-local", "ACfixture"
    for k, v in {"PUBLIC_BASE_URL": origin, "TWILIO_ACCOUNT_SID": account, "TWILIO_AUTH_TOKEN": secret,
                 "TWILIO_SUPERVISOR_NUMBER": "+919000000099"}.items():
        monkeypatch.setenv(k, v)
    fake = install_live(monkeypatch, content(input_transcription=types.Transcription(text="I smell gas leak.", finished=True)))
    signer = RequestValidator(secret).compute_signature
    form = {"CallSid": "CAfixture", "AccountSid": account}
    root = ET.fromstring(client.post("/api/twilio/voice", data=form, headers={
        "X-Twilio-Signature": signer(origin + "/api/twilio/voice", form)}).content)
    stream = root.find("Connect/Stream")
    params = {node.get("name"): node.get("value") for node in stream.findall("Parameter")}
    with client.websocket_connect("/ws/twilio", headers={"x-twilio-signature": signer(stream.get("url"), {})}) as ws:
        ws.send_json({"event": "connected"})
        ws.send_json({"event": "start", "start": {
            "accountSid": account, "callSid": "CAfixture", "streamSid": "MZfixture", "customParameters": params,
            "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1}}})
        def media(raw):
            ws.send_json({"streamSid": "MZfixture", "event": "media", "media": {"track": "inbound",
                         "payload": base64.b64encode(raw).decode()}})
        media(audioop.lin2ulaw(b"\x00\x08" * 160, 2))
        for _ in range(13):
            media(b"\xff" * 160)
        assert ws.receive_json() == {"event": "clear", "streamSid": "MZfixture"}
        # Warm standby keeps the same signed stream open and can speak its status.
        assert ws.receive_json()["event"] == "media"
        active = client.portal.call(desk.get, params["session"])
        assert active["status"] == "escalated"
        client.portal.call(desk.takeover, params["session"])
    blobs = [entry["audio"] for entry in fake.inbound if "audio" in entry]
    assert blobs and blobs[0].mime_type == "audio/pcm;rate=16000"
    assert 630 <= len(blobs[0].data) <= 640
    assert asyncio.run(desk.get(params["session"]))["status"] == "supervisor"
    redirect = root.findtext("Redirect")
    response = client.post(redirect, data=form, headers={"x-twilio-signature": signer(redirect, form)})
    number = ET.fromstring(response.content).find("Dial/Number")
    assert number.text == "+919000000099"
    whisper = number.get("url")
    brief = client.post(whisper, data=form, headers={"x-twilio-signature": signer(whisper, form)})
    assert "gas leak" in ET.fromstring(brief.content).findtext("Say")


@pytest.mark.asyncio
async def test_twilio_output_is_mulaw_8k_with_clear():
    ws = AsyncMock()
    channel = voice.AudioChannel(ws, "MZfixture")
    await channel.output(b"\x00\x00" * 480)
    packet = ws.send_json.await_args.args[0]
    assert packet["streamSid"] == "MZfixture"
    assert base64.b64decode(packet["media"]["payload"]) == b"\xff" * 160
    await channel.control("clear")
    ws.send_json.assert_awaited_with({"event": "clear", "streamSid": "MZfixture"})


@pytest.mark.asyncio
@pytest.mark.parametrize("vertex", [False, True])
async def test_official_sdk_serializes_provider_setup(monkeypatch, vertex):
    from google.genai._api_client import BaseApiClient
    monkeypatch.delenv("GEMINI_LIVE_MODEL", raising=False)
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", str(vertex))
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fixture-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    monkeypatch.setattr(BaseApiClient, "_async_access_token", AsyncMock(return_value="fixture-token"))
    socket = AsyncMock()
    socket.recv.return_value = b'{"setupComplete": {}}'
    connected = []
    @asynccontextmanager
    async def fixture_socket(uri, **kwargs):
        connected.append(uri)
        yield socket
    monkeypatch.setattr(genai_live, "ws_connect", fixture_socket)
    async with voice._connect_gemini("TANGLISH"):
        pass
    assert len(connected) == 1 and "BidiGenerateContent" in connected[0]
    setup = json.loads(socket.send.await_args.args[0])["setup"]
    assert setup["model"].endswith("gemini-live-2.5-flash-native-audio" if vertex else "gemini-3.8-live")
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    realtime = setup["realtimeInputConfig"]
    detection = realtime.get("automaticActivityDetection") or realtime["automatic_activity_detection"]
    assert detection["disabled"] is True
    assert "inputAudioTranscription" in setup and "outputAudioTranscription" in setup
    assert len(setup["tools"][0]["functionDeclarations"]) == len(voice.TOOLS)


@pytest.fixture
def gated_bridge(monkeypatch):
    service, channel, live = AsyncMock(), AsyncMock(), AsyncMock()
    service.get.return_value = {"status": "active", "revision": 10}
    service.input_text.return_value = service.get.return_value
    bridge = voice.Bridge(service, "test", channel, live)
    bridge.turn = 1
    bridge.caller = "Book an appointment for my AC."
    bridge.checked_input.set()
    # Distinct markers let the test check what was sent to the speaker, not just
    # which words appear later in the audit transcript.
    rendered = []
    def render(text):
        rendered.append(text)
        return b"\x44\x00" * 320
    monkeypatch.setattr(voice, "_trusted_pcm", render)
    return bridge, rendered


@pytest.mark.asyncio
async def test_audio_before_transcript_and_false_booking_never_reaches_speaker(gated_bridge):
    bridge, rendered = gated_bridge
    await bridge.handle(model_audio())
    bridge.channel.output.assert_not_awaited()
    await bridge.handle(content(output_transcription=types.Transcription(text="Your technician is booked for 10 AM.")))
    bridge.channel.output.assert_not_awaited()
    await bridge.handle(content(turn_complete=True))
    await asyncio.gather(*list(bridge.jobs))
    assert rendered == [voice.FAILURE]
    bridge.channel.output.assert_awaited_once_with(b"\x44\x00" * 320)
    bridge.service.agent_text.assert_awaited_once_with("test", voice.FAILURE)


@pytest.mark.asyncio
async def test_incomplete_or_missing_transcript_never_releases_native_pcm(gated_bridge):
    bridge, rendered = gated_bridge
    await bridge.handle(model_audio())
    await bridge.handle(content(turn_complete=True))
    await asyncio.gather(*list(bridge.jobs))
    assert rendered and all(c.args[0] != b"\x10\x00" * 480 for c in bridge.channel.output.await_args_list)


@pytest.mark.asyncio
async def test_receipt_bound_exact_native_confirmation_and_duplicate_id(gated_bridge):
    bridge, rendered = gated_bridge
    phrase = "Your appointment is booked for 10 AM IST. Ticket ZD-7721."
    bridge.service.invoke.return_value = {"success": True, "mode": "live", "status": "success",
                                         "externalId": "calendar-1", "confirmation": phrase}
    call = types.FunctionCall(id="gemini-317", name="book_service_visit", args={"appliance": "AC"})
    await bridge.tool_calls([call])
    response = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0]
    assert response.id == "gemini-317" and response.name == "book_service_visit"
    bridge.service.invoke.assert_awaited_once_with("test", "book_service_visit", {"appliance": "AC"}, call_id="gemini-317")
    await bridge.handle(model_audio())
    await bridge.handle(content(output_transcription=types.Transcription(text=phrase), turn_complete=True))
    await bridge.tool_calls([call])
    await asyncio.gather(*list(bridge.jobs))
    assert not rendered
    bridge.service.invoke.assert_awaited_once()
    bridge.channel.output.assert_awaited_once_with(b"\x10\x00" * 480)
    bridge.service.agent_text.assert_awaited_once_with("test", phrase)


@pytest.mark.asyncio
async def test_verified_receipt_with_wrong_spoken_ticket_replaced_before_playback(gated_bridge):
    bridge, rendered = gated_bridge
    bridge.confirmations["g-1"] = "Your visit is booked at 10 AM. Ticket ZD-7721."
    await bridge.handle(model_audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="Your visit is booked at 10 AM. Ticket ZD-7712."), turn_complete=True))
    await asyncio.gather(*list(bridge.jobs))
    assert rendered == [bridge.confirmations["g-1"]]
    bridge.channel.output.assert_awaited_once_with(b"\x44\x00" * 320)


@pytest.mark.asyncio
async def test_cancellation_before_transcript_prevents_dispatch(gated_bridge):
    bridge, _ = gated_bridge
    bridge.checked_input.clear()
    call = types.FunctionCall(id="g-2", name="book_service_visit", args={"appliance":"AC"})
    await bridge.handle(types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[call])))
    await asyncio.sleep(0)
    await bridge.handle(types.LiveServerMessage(tool_call_cancellation=types.LiveServerToolCallCancellation(ids=["g-2"])))
    bridge.checked_input.set()
    await asyncio.gather(*list(bridge.jobs))
    bridge.service.invoke.assert_not_awaited()
    bridge.live.send_tool_response.assert_not_awaited()
    bridge.channel.output.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancel_after_provider_dispatch_preserves_result_suppresses_speech(gated_bridge):
    bridge, rendered = gated_bridge
    started, release = asyncio.Event(), asyncio.Event()
    async def running(*args, **kwargs):
        started.set()
        await release.wait()
        return {"success":True,"status":"success","externalId":"ticket-1","confirmation":"Ticket 1 was created."}
    bridge.service.invoke.side_effect = running
    call = types.FunctionCall(id="g-3", name="create_ticket", args={"appliance":"AC","issue":"Cooling"})
    await bridge.handle(types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[call])))
    await asyncio.wait_for(started.wait(), 1)
    await bridge.handle(types.LiveServerMessage(tool_call_cancellation=types.LiveServerToolCallCancellation(ids=["g-3"])))
    release.set()
    await asyncio.gather(*list(bridge.jobs))
    assert bridge.results["g-3"][1]["externalId"]=="ticket-1"
    bridge.service.invoke.assert_awaited_once()
    bridge.live.send_tool_response.assert_not_awaited()
    bridge.channel.output.assert_not_awaited()
    assert not rendered


@pytest.mark.asyncio
async def test_standby_keeps_listening_blocks_tools_and_speaks_real_route(gated_bridge):
    bridge, rendered = gated_bridge
    notice = "Escalation VH-1943 is in the safety supervisor inbox. I can stay on the line."
    state = {"status":"escalated","revision":11,"escalation":{"reference":"VH-1943","confirmation":notice}}
    bridge.service.get.return_value = state
    bridge.service.input_text.return_value = state
    await bridge.policy_state(state)
    await asyncio.gather(*list(bridge.jobs))
    assert rendered == [notice] and not bridge.closed
    bridge.channel.control.assert_any_await("handoff", message=notice, reference="VH-1943", standby=True)
    await bridge.audio_in(b"\x00\x08"*320)
    await bridge.end_input()
    await bridge.handle(content(input_transcription=types.Transcription(text="I am still here.", finished=True)))
    await bridge.tool_calls([types.FunctionCall(id="g-no",name="soft_reset_appliance",args={"appliance":"AC"})])
    assert any("I am still here" in c.args[1] for c in bridge.service.input_text.await_args_list)
    bridge.service.invoke.assert_not_awaited()
    await asyncio.gather(*list(bridge.jobs))
    assert rendered[-1] == voice.WAITING
    with pytest.raises(voice.CallEnded):
        await bridge.policy_state({"status":"supervisor","revision":12})
    assert bridge.closed
    bridge.channel.control.assert_any_await("taken_over", message="Supervisor has control.")


@pytest.mark.asyncio
async def test_verified_calendar_with_failed_delivery_announces_precise_partial(gated_bridge):
    bridge, rendered = gated_bridge
    phrase = "Visit confirmed for tomorrow at 10 AM. Event E31. Email unverified."
    bridge.service.invoke.return_value = {
        "success": False, "status": "partial", "mode": "live", "bookingVerified": True,
        "externalId": "E31", "confirmation": phrase,
    }
    await bridge.tool_calls([types.FunctionCall(id="partial-1", name="book_service_visit", args={"appliance": "AC"})])
    await bridge.respond("Your email was sent.", b"untrusted", bridge.epoch)
    assert rendered == [phrase]
    bridge.channel.output.assert_awaited_once_with(b"\x44\x00" * 320)
    await asyncio.gather(*list(bridge.jobs))
