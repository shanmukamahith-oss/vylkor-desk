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
    assert detection["prefixpaddingms"] == 250 and detection["silencedurationms"] == 1300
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
    assert result["success"] is False and result["reasonCode"] == "sensor_unavailable"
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


@pytest.mark.parametrize(("initial", "bad", "repaired", "locale"), [
    ("తెలుగులో మాట్లాడండి.", "దయచేసి മറ്റൊരു సమయం చెప్పండి.", "మీకు ఏ సమయం సరిపోతుంది?", "te"),
    ("हिंदी में बोलिए।", "कृपया કરવામાં समय बताइए।", "आपको कौन सा समय ठीक लगेगा?", "hi"),
    ("தமிழில் பேசுங்கள்.", "உங்கள் ಸಮಯ சொல்லுங்கள்.", "உங்களுக்கு எந்த நேரம் வசதியாக இருக்கும்?", "ta"),
    ("ಕನ್ನಡದಲ್ಲಿ ಮಾತನಾಡಿ.", "ನಿಮ್ಮ ಸಮಯ తెలపండి.", "ನಿಮಗೆ ಯಾವ ಸಮಯ ಅನುಕೂಲ?", "kn"),
])
async def test_native_script_gate_discards_unheard_audio_and_releases_only_valid_retry(bridge, initial, bad, repaired, locale):
    await heard(bridge, initial)
    assert bridge.lang == locale
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text=bad), turn_complete=True))
    bridge.channel.output.assert_not_awaited()
    await settle(bridge)
    bridge.service.agent_text.assert_not_awaited()
    assert "Rephrase" in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    await bridge.handle(audio())
    bridge.channel.output.assert_not_awaited()
    await bridge.handle(content(output_transcription=types.Transcription(text=repaired), turn_complete=True))
    await settle(bridge)
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.service.agent_text.assert_awaited_once_with("session", repaired)
    assert len(controls(bridge, "audio_start")) == len(controls(bridge, "audio_end")) == 1


async def test_pause_and_a_second_unsolicited_completion_do_not_play(bridge):
    for phrase in ("Uh, can you help to...", "Let me speak first."):
        await heard(bridge, phrase)
        await bridge.handle(audio())
        await bridge.handle(content(output_transcription=types.Transcription(text="Can I help?"), turn_complete=True))
    bridge.channel.output.assert_not_awaited()
    await heard(bridge, "Could you tell me why the fan stopped?")
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="Is the switch on?"), turn_complete=True))
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="Anything else?"), turn_complete=True))
    await settle(bridge)
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.service.agent_text.assert_awaited_once_with("session", "Is the switch on?")


async def test_unsolicited_priority_receipt_is_not_injected_after_request_to_continue_booking(bridge):
    receipt = {"priority": "urgent", "reference": "ESC-TEST", "contactMode": "priority_follow_up", "target": "supervisor"}
    bridge.service.input_text.return_value = {"priorityContact": receipt, "transcript": [
        {"speaker": "caller", "text": "No, don't ask a senior technician to contact me. Just book ten tomorrow."}]}
    bridge.service.invoke.side_effect = voice.DeskError("This caller turn did not request staff follow-up.", 422)
    await heard(bridge, bridge.service.input_text.return_value["transcript"][0]["text"])
    await bridge.handle(invoke("escalate_to_supervisor", reason="MANUAL_REQUEST"))
    await settle(bridge)
    bridge.service.priority_receipt.assert_not_called()
    bridge.live.send_client_content.assert_not_called()
    assert bridge.live.send_tool_response.await_args.kwargs["function_responses"][0].response["reasonCode"] == "caller_consent_required"


async def test_availability_dispatch_and_structured_reply(bridge):
    sample = {"slot": "2026-12-14T10:00:00+05:30", "localTime": "10:00 AM", "holdKey": "internal"}
    bridge.service.available_visit_slots.return_value = {"slots": [sample], "date": "2026-12-14", "timezone": "Asia/Kolkata",
        "holdExpiresAt": "2026-12-13T14:25:00+05:30", "confirmation": "Internal wording", "status": "success"}
    await heard(bridge, "What times are free tomorrow?")
    await bridge.handle(invoke("get_available_visit_slots", date="tomorrow"))
    await settle(bridge)
    bridge.service.available_visit_slots.assert_awaited_once_with("session", "tomorrow", bridge.turn.id, bridge.turn.text)
    facts = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0].response
    assert facts["slots"] == [{"slot": sample["slot"], "localTime": "10:00 AM"}] and "confirmation" not in facts


def test_spontaneous_telugu_and_customer_facts_hide_internal_staff_jargon():
    assert voice.phrases.language("AUTO", "రేపు సాయంత్రం 5:00 కి చేయండి ప్లీజ్.", "en") == "te"
    assert voice.phrases.script_issue("ప్రాధాన్యత అనుసరణ హెచ్చరిక ఆమోదించబడింది", "te") == "internal_phrase"
    receipt = {"priority": "urgent", "reference": "ESC-123", "reason": "MANUAL_REQUEST", "status": "Escalation accepted",
               "alertAccepted": True, "customerAlertAccepted": False, "confirmation": "Priority follow-up alert accepted"}
    assert voice.Bridge.model_result(receipt) == {"status": "ok", "reference": "ESC-123", "priority": "urgent",
        "target": "supervisor", "followUpChannels": ["phone", "email"], "customerEmailSent": False, "staffEmailSent": True}


async def test_new_native_caller_speech_stops_paced_validated_audio_after_model_turn_ended(bridge):
    await heard(bridge, "తెలుగులో మాట్లాడండి.")
    large = content(model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(data=PCM * 100, mime_type="audio/pcm"))]))
    await bridge.handle(large)
    await bridge.handle(content(output_transcription=types.Transcription(text="ఏది ముందుగా చూద్దాం?"), turn_complete=True))
    await asyncio.sleep(.02)
    delivered = sum(len(c.args[0]) for c in bridge.channel.output.await_args_list)
    assert 0 < delivered <= 48000 * .24
    await heard(bridge, "ఆగండి. ముందు నేను చెప్తాను.")
    count = bridge.channel.output.await_count
    await asyncio.sleep(.08)
    assert bridge.channel.output.await_count == count and bridge.playback_job.cancelled()
    assert len(controls(bridge, "clear")) == 1
    await settle(bridge)
    bridge.service.agent_text.assert_not_awaited()


@pytest.mark.parametrize(("lang", "tomorrow", "five", "ten"), [
    ("te", "రేపు", "ఐదు", "పది"), ("hi", "कल", "पाँच", "दस"),
    ("ta", "நாளை", "ஐந்து", "பத்து"), ("kn", "ನಾಳೆ", "ಐದು", "ಹತ್ತು")])
def test_verified_readback_uses_native_day_and_clock_without_provider_ids(lang, tomorrow, five, ten):
    from datetime import datetime
    from backend.visit_voice import appointment_readback
    now = datetime.fromisoformat("2026-12-13T15:28:00+05:30")
    for time, word in (("17:00", five), ("10:00", ten)):
        slot = f"2026-12-14T{time}:00+05:30"
        booking = {"bookingVerified":True, "slot":slot, "customerEmailSent":True, "externalId":"private-provider-id"}
        recap = appointment_readback(booking, "book_service_visit", lang, now)
        assert tomorrow in recap and word in recap and not voice.phrases.script_issue(recap, lang)
        row = {"kind":"booking", "slot":slot, "status":"scheduled", "latestUpdate":"private staff words"}
        lookup = appointment_readback({"found":True, "records":[row]}, "get_ticket_status", lang, now)
        assert lookup and recap.startswith(lookup) and lookup != recap
        assert not appointment_readback({"found":True, "records":[{**row, "status":"cancelled"}]}, "get_ticket_status", lang, now)
        assert not appointment_readback({"slot":slot, "bookingVerified":False}, "book_service_visit", lang, now)


async def test_verified_native_recap_retries_only_speech_and_acknowledges_once(bridge, capsys):
    from datetime import datetime
    await heard(bridge, "రేపు సాయంత్రం ఐదు గంటలకు బుక్ చేయండి.")
    bridge.turn.observed_at = datetime.fromisoformat("2026-12-13T15:28:00+05:30")
    bridge.service.book_requested_visit.return_value = {"slot":"2026-12-14T17:00:00+05:30", "bookingVerified":True,
        "success":True, "messageId":"gmail-private", "externalId":"calendar-private", "ticketId":"private-ticket"}
    await bridge.handle(invoke("book_service_visit", appliance="AC"))
    await settle(bridge)
    payload = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0].response
    recap = payload["customerReadback"]
    assert list(sorted(payload)) == ["bookingVerified", "customerReadback", "status"]
    assert "రేపు సాయంత్రం ఐదు గంటలకు" in recap and "ఈమెయిల్" in recap
    for mixed in ("రేపు tomorrow అని", "రేపు કરવામાં అని"):
        await bridge.handle(audio())
        await bridge.handle(content(output_transcription=types.Transcription(text=mixed), turn_complete=True))
        bridge.channel.output.assert_not_awaited()
        assert recap in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    # Even a mistaken model-side *different* mutating tool on the repair turn cannot execute.
    await bridge.handle(invoke("create_ticket", ident="invented", appliance="AC", issue="Example"))
    await settle(bridge)
    bridge.service.invoke.assert_not_awaited()
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text=recap), turn_complete=True))
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text=recap), turn_complete=True))
    await settle(bridge)
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.service.book_requested_visit.assert_awaited_once()
    bridge.service.agent_text.assert_awaited_once_with("session", recap)
    log = capsys.readouterr().out
    assert '"foreignScripts": ["LATIN"]' in log and '"foreignScripts": ["GUJARATI"]' in log
    assert "tomorrow" not in log and "કરવામાં" not in log and "calendar-private" not in log


@pytest.mark.parametrize(("lang","native_request","morning","evening","day"), [
    ("hi", "अब हिंदी में बात कीजिए। सोमवार इक्कीस दिसंबर को सुबह एसी की जांच के लिए कौन से समय उपलब्ध हैं?", "सुबह नौ बजे", "शाम ५:३० बजे","दिसंबर"),
    ("te", "తెలుగులో మాట్లాడండి. సోమవారం ఉదయం ఏ సమయాలు ఖాళీగా ఉన్నాయి?", "ఉదయం తొమ్మిది గంటలకు", "సాయంత్రం ౫:౩౦ గంటలకు","డిసెంబరు"),
    ("ta", "தமிழில் பேசுங்கள். திங்கட்கிழமை எந்த நேரங்கள் காலியாக உள்ளன?", "காலை ஒன்பது மணிக்கு", "மாலை ௫:௩௦ மணிக்கு","டிசம்பர்")])
async def test_available_slots_use_native_clocks_and_preserve_exact_provider_slots(bridge,lang,native_request,morning,evening,day):
    from datetime import datetime
    await heard(bridge,native_request)
    bridge.turn.observed_at=datetime.fromisoformat("2026-12-13T18:30:00+05:30")
    slots=[{"slot":"2026-12-21T09:00:00+05:30","localTime":"9:00 AM"},
           {"slot":"2026-12-21T17:30:00+05:30","localTime":"5:30 PM"}]
    bridge.service.available_visit_slots.return_value={"date":"2026-12-21","status":"available","slots":slots,"success":True}
    await bridge.handle(invoke("get_available_visit_slots", date="2026-12-21"))
    await settle(bridge)
    payload=bridge.live.send_tool_response.await_args.kwargs["function_responses"][0].response
    assert [row["slot"] for row in payload["slots"]] == [row["slot"] for row in slots]
    assert [row["localTime"] for row in payload["slots"]] == [morning,evening]
    assert all(day in row["spokenDate"] for row in payload["slots"])
    assert slots[0]["localTime"] == "9:00 AM" and not payload.get("bookingVerified")
    assert voice.phrases.script_issue(morning+" AM",lang)=="foreign_script"
    assert not voice.phrases.script_issue(morning,lang)


def test_hindi_callback_time_keeps_the_corrected_slot_without_latin_markers():
    from datetime import datetime
    actual = "2026-12-13T21:15:00+05:30"
    payload = voice.Bridge.model_result({"success":True, "status":"scheduled", "slot":actual,
        "localTime":"09:15 PM IST", "localDate":"13 December 2026", "localDay":"today"}, "hi",
        datetime.fromisoformat("2026-12-13T18:30:00+05:30"))
    assert payload["slot"] == actual and payload["localTime"] == "रात ९:१५ बजे" and payload["localDay"] == "आज"
    assert not voice.phrases.script_issue(payload["localDay"]+" "+payload["localTime"],"hi")


@pytest.mark.parametrize(("hour","word"), [(4,"रात"),(5,"सुबह"),(16,"दोपहर"),(17,"शाम"),(20,"शाम"),(21,"रात")])
def test_spoken_period_matches_the_offered_window(hour, word):
    from datetime import datetime
    from backend.visit_voice import native_date_time
    from backend.phone_periods import requested_daypart
    moment=datetime.fromisoformat(f"2026-12-21T{hour:02d}:00:00+05:30")
    assert native_date_time(moment, "hi", moment)[1] == word and requested_daypart(word).allows(hour)
