import asyncio
import json
import time
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from google.genai import live as genai_live
from google.genai import types
from starlette.websockets import WebSocketDisconnect

from backend import voice
from backend.service import Desk
from backend.storage import MemoryStore


PCM = b"\x19\x03" * 480
PROFILE = {"uid": "customer-1", "name": "Asha Rao", "phone": "+12025550160", "address": {"city": "Chennai"}}


def content(**fields):
    return types.LiveServerMessage(server_content=types.LiveServerContent(**fields))


def audio():
    return content(model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(
        data=PCM, mime_type="audio/pcm;rate=24000"))]))


@pytest.mark.parametrize("vertex", [True, False])
async def test_official_sdk_serializes_single_voice_and_waits_for_setup(monkeypatch, vertex):
    from google.genai._api_client import BaseApiClient
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", str(vertex))
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "fixture-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture-key")
    monkeypatch.setattr(BaseApiClient, "_async_access_token", AsyncMock(return_value="fixture-token"))
    socket = AsyncMock()
    socket.recv.return_value = b'{"setupComplete": {}}'
    @asynccontextmanager
    async def fixture_socket(uri, **kwargs):
        yield socket
    monkeypatch.setattr(genai_live, "ws_connect", fixture_socket)
    context = voice.customer_context({"customerProfile": PROFILE, "_refundThreshold": 8750} if vertex else {"customerProfile": PROFILE})
    async with voice._connect_gemini("AUTO", context):
        pass
    setup = json.loads(socket.send.await_args.args[0])["setup"]
    cfg = setup["generationConfig"]
    assert cfg["responseModalities"] == ["AUDIO"]
    def folded(obj):
        return {k.replace("_", "").lower(): folded(v) for k, v in obj.items()} if isinstance(obj, dict) else obj
    assert folded(cfg)["speechconfig"]["voiceconfig"]["prebuiltvoiceconfig"]["voicename"] == "Kore"
    system = setup["systemInstruction"]["parts"][0]["text"]
    assert "Chennai" in system
    assert f"Refund threshold INR {8750 if vertex else 5000}" in system
    tools = {f["name"]: f for f in setup["tools"][0]["functionDeclarations"]}
    assert set(tools) == voice.CUSTOMER_TOOLS | {"schedule_callback"}
    assert "Never claim success" in system and "customer" in system
    detection = folded(setup["realtimeInputConfig"])["automaticactivitydetection"]
    assert detection["startofspeechsensitivity"] == "START_SENSITIVITY_LOW"
    assert detection["endofspeechsensitivity"] == "END_SENSITIVITY_LOW"
    assert detection["prefixpaddingms"] == 250 and detection["silencedurationms"] == 800
    socket.recv.return_value = b'{}'
    with pytest.raises(RuntimeError, match="did not acknowledge"):
        async with voice._connect_gemini("AUTO", {}):
            pass


def test_websocket_checks_origin_identity_and_session_ownership(monkeypatch):
    desk=Desk(MemoryStore())
    session=asyncio.run(desk.create(customer_profile=PROFILE))
    app=FastAPI()
    app.include_router(voice.make_voice_router(desk))
    fake=AsyncMock(return_value={"uid":"another-customer"})
    monkeypatch.setattr(voice,"identity_from_connection",fake)
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/voice",headers={"Origin":"https://unrelated.example"}):
                pass
        with client.websocket_connect("/ws/voice",headers={"Origin":"http://testserver"}) as socket:
            socket.send_json({"type":"auth","sessionId":session["id"],"token":session["accessToken"]})
            assert "denied" in socket.receive_json()["message"]
        fake.side_effect=HTTPException(401)
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws/voice",headers={"Origin":"http://testserver"}):
                pass

@pytest.mark.parametrize(("event", "kind", "decoded"), [
    ({"type": "menu_select", "option": "1", "appliance": "AC"}, "menu_select", '{"option": "1", "appliance": "AC"}'),
    ({"type": "handoff_select", "target": "continue"}, "handoff_select", "continue"),
    ({"type": "customer_text", "text": "  Track my complaint  "}, "customer_text", "Track my complaint"),
])
async def test_authenticated_channel_decodes_only_known_caller_controls(event, kind, decoded):
    socket = AsyncMock()
    socket.receive.return_value = {"type": "websocket.receive", "text": json.dumps(event)}
    assert await voice.AudioChannel(socket).next_input() == (kind, decoded.encode())


@pytest.mark.parametrize("event", [
    {"type": "menu_select", "option": "8"},
    {"type": "menu_select", "option": "1", "appliance": "arbitrary phone number"},
    {"type": "handoff_select", "target": "supplied unverified number"},
    {"type": "customer_text", "text": " "},
])
async def test_caller_controls_reject_unrecognized_routes(event):
    socket = AsyncMock()
    socket.receive.return_value = {"type": "websocket.receive", "text": json.dumps(event)}
    with pytest.raises(ValueError):
        await voice.AudioChannel(socket).next_input()



@pytest.fixture
def bridge():
    return voice.Bridge(AsyncMock(), "session", AsyncMock(), AsyncMock())


async def settle(bridge):
    while bridge.jobs:
        await asyncio.gather(*list(bridge.jobs))


async def heard(bridge, text, *, finished=True):
    await bridge.handle(content(input_transcription=types.Transcription(text=text, finished=finished)))


def invoke(name, ident="function-1", **args):
    return types.LiveServerMessage(tool_call=types.LiveServerToolCall(
        function_calls=[types.FunctionCall(name=name, id=ident, args=args)]))


def controls(bridge, kind):
    return [c.kwargs for c in bridge.channel.control.await_args_list if c.args == (kind,)]


async def test_native_audio_reaches_browser_before_transcript_turn_completion_or_firestore(bridge):
    gate = asyncio.Event()
    async def delayed(*args, **kwargs):
        await gate.wait()
    bridge.service.input_text.side_effect = delayed
    await heard(bridge, "My refrigerator is not cooling.")
    await bridge.handle(audio())
    bridge.channel.output.assert_awaited_once_with(PCM)
    assert not bridge.turn.save.done() and controls(bridge, "audio_start")[0]["voice"] == "Kore"
    await bridge.handle(audio())
    assert len(controls(bridge, "audio_start")) == 1 and not controls(bridge, "audio_end")
    await bridge.handle(content(turn_complete=True, output_transcription=types.Transcription(text="Is the door closing?")))
    assert len(controls(bridge, "audio_end")) == 1
    gate.set()
    await settle(bridge)
    bridge.service.agent_text.assert_awaited_once_with("session", "Is the door closing?")


async def test_genuine_interrupted_is_only_source_of_mid_call_clear(bridge):
    await bridge.handle(audio())
    await bridge.audio_in(b"\x10\x20" * 320)
    assert not controls(bridge, "clear")
    await bridge.handle(content(interrupted=True))
    assert controls(bridge, "clear") == [{"source":"gemini-interrupted"}]
    await bridge.handle(audio())
    assert len(controls(bridge, "audio_start")) == 2
    await settle(bridge)
    bridge.service.interrupt.assert_awaited_once_with("session")


async def test_native_function_waits_for_real_caller_asr_without_stalling_receive(bridge):
    bridge.service.invoke.return_value = {"success": True, "status":"success", "found":True, "reference":"VD-123"}
    await bridge.handle(invoke("get_ticket_status"))
    await asyncio.sleep(0)
    bridge.service.invoke.assert_not_awaited()
    await heard(bridge, "Can you track my complaint?")
    await settle(bridge)
    bridge.service.invoke.assert_awaited_once()
    response = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0]
    assert response.name == "get_ticket_status" and response.response["reference"] == "VD-123"
    bridge.channel.output.assert_not_awaited()


async def test_cancelled_native_reply_preserves_inflight_durable_result(bridge):
    gate, started = asyncio.Event(), asyncio.Event()
    async def slow(*args, **kwargs):
        started.set()
        await gate.wait()
        return {"status":"success","success":True,"externalId":"ticket1"}
    bridge.service.invoke.side_effect = slow
    await heard(bridge, "Track my ticket.")
    req = invoke("get_ticket_status")
    await bridge.handle(req)
    await started.wait()
    await bridge.handle(types.LiveServerMessage(tool_call_cancellation=types.LiveServerToolCallCancellation(ids=["function-1"])))
    await bridge.handle(req)
    gate.set()
    await settle(bridge)
    bridge.service.invoke.assert_awaited_once()
    bridge.live.send_tool_response.assert_not_awaited()
    assert controls(bridge,"tool_completed")[0]["externalId"] == "ticket1"


async def test_timed_callback_fallback_and_native_tool_share_one_receipt(bridge, monkeypatch):
    from backend import callbacks
    callback = AsyncMock(return_value={"success":True,"status":"scheduled","id":"CB-1","externalId":"CB-1",
                                       "calendarUrl":"https://calendar.google.com/example","emailSent":True})
    monkeypatch.setattr(callbacks, "execute_voice_callback", callback)
    statement = "Please call me back in two minutes about the refrigerator."
    await heard(bridge, statement)
    await settle(bridge)
    callback.assert_awaited_once_with(bridge.service, "session", {}, statement, bridge.turn.id, "en",
                                      recorded=bridge.service.input_text.return_value)
    data = bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    assert "CB-1" in data and "Shall" not in data
    await bridge.handle(invoke("schedule_callback"))
    await settle(bridge)
    callback.assert_awaited_once()
    assert bridge.live.send_tool_response.await_args.kwargs["function_responses"][0].response["alreadyReported"]
    assert controls(bridge, "tool_completed")[0]["status"] == "success"


async def test_failed_tool_returns_failure_without_success_or_audio(bridge):
    bridge.service.invoke.side_effect = voice.DeskError("Paired device has no current sensor reading.",422)
    await heard(bridge, "Diagnose the cooling problem.")
    await bridge.handle(invoke("diagnose_or_reset_appliance", operation="diagnose", appliance="AC"))
    await settle(bridge)
    result = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0].response
    assert result["success"] is False and "no current sensor" in result["error"]
    bridge.channel.output.assert_not_awaited()
    assert controls(bridge,"tool_completed")[0]["status"] == "error"


async def test_customer_model_cannot_invoke_internal_delivery_or_an_ungrounded_tool(bridge):
    await heard(bridge, "Tell me my booking status.")
    result = await bridge.operation(bridge.turn,"send_dispatch",{},"unavailable")
    assert result["success"] is False
    bridge.service.invoke.assert_not_awaited()
    empty = bridge.next_turn()
    result = await bridge.operation(empty,"create_ticket",{},"no-caller")
    assert result["success"] is False
    bridge.service.invoke.assert_not_awaited()


async def test_trailing_asr_chunk_joins_its_original_caller_row_while_audio_is_streaming(bridge):
    await heard(bridge, "The refrigerator ", finished=False)
    await bridge.handle(audio())
    await heard(bridge, "stopped cooling.", finished=True)
    await bridge.handle(content(turn_complete=True))
    await heard(bridge, "It also beeps.", finished=True)
    await settle(bridge)
    calls = bridge.service.input_text.await_args_list
    assert [c.args[2] for c in calls] == ["voice-1", "voice-1", "voice-2"]
    assert [c.args[1] for c in calls][-2:] == ["The refrigerator stopped cooling.", "It also beeps."]


async def test_profile_context_excludes_staff_messages_and_private_credentials():
    context = voice.customer_context({"customerProfile":{**PROFILE,"refreshToken":"fake-token"},
            "recentRecords":[{"reference":"VD-01", "staffConversation":"private content"}],
            "_token":"private", "_scheduledCallback":{"issue":"lost cooling", "email":"private"}})
    assert "private" not in json.dumps(context) and "fake-token" not in json.dumps(context)
    assert context["scheduledCallback"]["issue"] == "lost cooling"


async def test_upstream_business_failure_does_not_erase_speaker_audio(bridge):
    gate = asyncio.Event()
    async def fail(*args, **kwargs):
        await gate.wait()
        raise RuntimeError("Transport interrupted")
    bridge.service.invoke.side_effect = fail
    await heard(bridge,"Check my appliance.")
    await bridge.handle(invoke("diagnose_or_reset_appliance",appliance="AC",operation="diagnose"))
    await asyncio.sleep(0)
    await bridge.handle(audio())
    bridge.channel.output.assert_awaited_once_with(PCM)
    gate.set()
    await settle(bridge)
    assert bridge.live.send_tool_response.await_args.kwargs["function_responses"][0].response["success"] is False


async def test_resumable_handle_can_arrive_before_any_audio_or_asr(bridge):
    storage = []
    async def update(_sid, apply):
        doc = {}; apply(doc); storage.append(doc)
    bridge.service.store.update.side_effect = update
    for handle in ("old", "fresh"):
        await bridge.handle(types.LiveServerMessage(session_resumption_update=types.LiveServerSessionResumptionUpdate(
            resumable=True, new_handle=handle)))
    await settle(bridge)
    assert storage[-1]["_resumeHandle"] == "fresh"
    bridge.channel.output.assert_not_awaited()


def test_native_ticket_result_does_not_pass_staff_messages_to_the_voice():
    result = voice.Bridge.model_result({"records":[{"status":"open","latestUpdate":"private staff reply"}],
                                        "confirmation":"Latest update: private staff reply.", "externalId":"VD-123"})
    assert result == {"records":[{"status":"open"}], "externalId":"VD-123"}


async def test_booking_function_accounts_for_late_caller_clock_suffix(monkeypatch, bridge):
    from backend import callbacks
    callback = AsyncMock(return_value={"success":True,"slot":"2026-12-13T23:52:00+05:30",
            "localDate":"2026-12-13","localTime":"11:52 PM IST","localDay":"today"})
    monkeypatch.setattr(callbacks,"execute_voice_callback", callback)
    await heard(bridge, "Schedule my callback at 11", finished=False)
    await bridge.handle(invoke("schedule_callback"))
    await asyncio.sleep(.02)
    callback.assert_not_awaited()
    await bridge.handle(content(turn_complete=True))
    await heard(bridge, ":52 PM tonight.", finished=True)
    await settle(bridge)
    callback.assert_awaited_once_with(bridge.service, "session", {}, "Schedule my callback at 11:52 PM tonight.", "voice-1", "en",
                                      recorded=bridge.service.input_text.return_value)
    reply = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0].response
    assert reply["localDay"] == "today" and reply["localTime"] == "11:52 PM IST"


@pytest.mark.asyncio
async def test_opt_in_pcm_cadence_reports_timings_after_the_native_audio(bridge, capsys):
    bridge.cadence_enabled = True
    await bridge.handle(audio())
    bridge.channel.output.assert_awaited_once_with(PCM)
    assert capsys.readouterr().out == ""
    await bridge.handle(content(turn_complete=True))
    record = json.loads(capsys.readouterr().out)
    assert set(record) == {"event", "call", "reason", "maxLoopDelayMs", "packets"}
    assert record["event"] == "voice_pcm_cadence" and record["reason"] == "turn_complete"
    assert len(record["call"]) == 16 and record["call"] != bridge.sid
    assert len(record["packets"]) == 1 and record["packets"][0][1] == round(len(PCM) / 48)
    assert record["packets"][0][2] >= 0 and not bridge.packet_times
