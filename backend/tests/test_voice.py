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
PROFILE = {"uid": "customer-1", "name": "Asha Rao", "phone": "+919000000001", "address": {"city": "Chennai"}}


def content(**fields):
    return types.LiveServerMessage(server_content=types.LiveServerContent(**fields))


def audio():
    return content(model_turn=types.Content(parts=[types.Part(inline_data=types.Blob(
        data=PCM, mime_type="audio/pcm;rate=24000"))]))


async def generation(bridge, text):
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text=text), turn_complete=True))
    await asyncio.gather(*list(bridge.jobs))


@pytest.fixture
def bridge():
    desk, channel, live = AsyncMock(), AsyncMock(), AsyncMock()
    desk.get.return_value = {"status": "active", "revision": 7}
    desk.input_text.return_value = desk.get.return_value
    b = voice.Bridge(desk, "session", channel, live)
    b.turn = 1
    b.caller = "Book a technical specialist."
    b.checked_input.set()
    return b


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
    async with voice._connect_gemini("AUTO", {"customerProfile": PROFILE, "recentRecords": []}):
        pass
    setup = json.loads(socket.send.await_args.args[0])["setup"]
    cfg = setup["generationConfig"]
    assert cfg["responseModalities"] == ["AUDIO"]
    def folded(obj):
        return {k.replace("_", "").lower(): folded(v) for k, v in obj.items()} if isinstance(obj, dict) else obj
    assert folded(cfg)["speechconfig"]["voiceconfig"]["prebuiltvoiceconfig"]["voicename"] == "Kore"
    assert "Chennai" in setup["systemInstruction"]["parts"][0]["text"]
    tools = {f["name"]: f for f in setup["tools"][0]["functionDeclarations"]}
    assert tools["book_service_visit"]["behavior"] == "NON_BLOCKING"
    assert "send_receipt" not in tools and "prepare_service_visit" in tools and "get_ticket_status" in tools
    socket.recv.return_value = b'{}'
    with pytest.raises(RuntimeError, match="did not acknowledge"):
        async with voice._connect_gemini("AUTO", {}):
            pass


async def test_proactive_personal_greeting_then_service_menu_use_same_native_session(bridge):
    bridge.turn = 0
    first = voice.greeting({"customerProfile": PROFILE})
    await bridge.open(first)
    assert "Asha" in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    await generation(bridge, first)
    assert voice.MENU in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    await generation(bridge, voice.MENU)
    assert bridge.channel.output.await_count == 2
    for call in bridge.channel.control.await_args_list:
        if call.args == ("audio_start",):
            assert call.kwargs["source"] == "gemini-native" and call.kwargs["voice"] == "Kore"


async def test_unsupported_statement_is_replaced_by_a_real_native_retake(bridge):
    await generation(bridge, "The technician is booked for 10 AM.")
    bridge.channel.output.assert_not_awaited()
    assert voice.FAILURE in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    await generation(bridge, voice.FAILURE)
    bridge.channel.output.assert_awaited_once_with(PCM)


async def test_missing_transcript_does_not_release_native_bytes(bridge):
    await generation(bridge, "")
    bridge.channel.output.assert_not_awaited()
    bridge.live.send_client_content.assert_awaited_once()


async def test_receipt_confirmation_is_bound_to_original_id_and_result(bridge):
    phrase = "Your visit is booked. You can find the ticket in your account."
    bridge.service.invoke.return_value = {"status":"success","success":True,"externalId":"event-66","confirmation":phrase}
    fc = types.FunctionCall(id="g-1", name="book_service_visit", args={"appliance":"AC"})
    await bridge.tool_calls([fc])
    r = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0]
    assert (r.id, r.name, r.response["externalId"], r.response["spokenConfirmation"]) == ("g-1", fc.name, "event-66", phrase)
    assert r.scheduling == types.FunctionResponseScheduling.WHEN_IDLE
    await generation(bridge, "Your ticket is VKT-WRONG.")
    bridge.channel.output.assert_not_awaited()
    await generation(bridge, phrase)
    await bridge.tool_calls([fc])
    bridge.service.invoke.assert_awaited_once()
    bridge.channel.output.assert_awaited_once_with(PCM)
    assert {"tool_started","tool_completed","notice","workspace_latency"} <= {c.args[0] for c in bridge.channel.control.await_args_list}


async def test_failed_delivery_uses_only_verified_partial_result(bridge):
    phrase = "Your visit is booked. We could not confirm email delivery."
    bridge.service.invoke.return_value = {"status":"partial","success":False,"bookingVerified":True,
                                         "externalId":"E31","confirmation":phrase}
    await bridge.tool_calls([types.FunctionCall(id="x", name="book_service_visit", args={})])
    await generation(bridge, "Your email was sent.")
    bridge.channel.output.assert_not_awaited()
    await generation(bridge, phrase)
    bridge.channel.output.assert_awaited_once_with(PCM)


async def test_diagnostic_conversation_and_short_utterance(bridge):
    bridge.turn = 0
    await bridge.audio_in(b"\x00\x04" * 320)
    for _ in range(20):
        await bridge.audio_in(bytes(640))
    assert not bridge.speaking and bridge.model_clock is not None
    bridge.last_voiced = bridge.model_clock = time.monotonic() - .21
    bridge.caller = "My television has no picture."
    await generation(bridge, "Is the power light on and can you hear any sound?")
    bridge.channel.output.assert_awaited_once_with(PCM)
    model = [c.kwargs["ms"] for c in bridge.channel.control.await_args_list if c.args[0] == "model_latency"]
    assert len(model) == 1 and 200 <= model[0] < 1000
    assert any(c.args[0]=="latency" for c in bridge.channel.control.await_args_list)


async def test_block_hazardous_repair_advice(bridge):
    bridge.caller="My TV has no display."
    await generation(bridge, "Open the rear panel and touch the exposed wire.")
    bridge.channel.output.assert_not_awaited()


async def test_barge_in_flushes_and_new_question_can_receive_native_audio(bridge):
    bridge.speaking = False
    bridge.queued_until = time.monotonic() + 1
    await bridge.audio_in(b"\x00\x08" * 320)
    assert bridge.speaking
    await bridge.handle(content(interrupted=True))
    await bridge.end_input()
    bridge.caller = "My fridge is warm."
    await generation(bridge, "Is the door sealing properly?")
    bridge.channel.control.assert_any_await("clear")
    bridge.service.interrupt.assert_awaited_once()
    bridge.channel.output.assert_awaited_once_with(PCM)


async def test_duplicate_cancellation_keeps_durable_business_result(bridge):
    started, release = asyncio.Event(), asyncio.Event()
    async def delayed(*args, **kwargs):
        started.set()
        await release.wait()
        return {"status":"success","success":True,"externalId":"VKT-12","confirmation":"Your ticket was created."}
    bridge.service.invoke.side_effect = delayed
    call = types.FunctionCall(id="g-3", name="create_ticket", args={"appliance":"AC","issue":"Cooling"})
    await bridge.handle(types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[call])))
    await asyncio.wait_for(started.wait(), 1)
    bridge.cancel_calls(["g-3"])
    release.set()
    await asyncio.gather(*list(bridge.jobs))
    assert bridge.results["g-3"][1]["externalId"] == "VKT-12"
    bridge.live.send_tool_response.assert_not_awaited()
    bridge.channel.output.assert_not_awaited()


async def test_cancel_before_transcript_wait_completes(bridge):
    bridge.checked_input.clear()
    call=types.FunctionCall(id="g-2",name="book_service_visit",args={})
    await bridge.handle(types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[call])))
    await asyncio.sleep(0)
    bridge.cancel_calls(["g-2"])
    bridge.checked_input.set()
    await asyncio.gather(*list(bridge.jobs))
    bridge.service.invoke.assert_not_awaited()


async def test_standby_can_speak_and_listen_until_takeover(bridge):
    case={"reference":"ESC-777","route":"Safety & Field Emergency Supervisor","alertAccepted":True,
          "routingStatus":"verified","confirmation":"Safety alert accepted."}
    state={"revision":8,"status":"escalated","escalation":case}
    bridge.service.get.return_value = state
    bridge.service.input_text.return_value = state
    await bridge.policy_state(state)
    await asyncio.gather(*list(bridge.jobs))
    phrase = bridge.confirmations["handoff"]
    assert "Safety & Field" in phrase and not bridge.closed
    await generation(bridge, phrase)
    bridge.channel.output.assert_awaited_once_with(PCM)
    await bridge.audio_in(b"\x00\x08" * 320)
    await bridge.end_input()
    await bridge.handle(content(input_transcription=types.Transcription(text="I am here.",finished=True)))
    assert bridge.service.input_text.await_args.args[1]=="I am here."
    await asyncio.gather(*list(bridge.jobs))
    assert voice.WAITING in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    await generation(bridge, voice.WAITING)
    assert bridge.channel.output.await_count == 2
    with pytest.raises(voice.CallEnded):
        await bridge.policy_state({"status":"supervisor","revision":9})
    assert bridge.closed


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

def test_native_receipt_accepts_spoken_day_and_phone_but_rejects_wrong_digit():
    result={"slot":"2026-12-09T11:00:00+05:30","confirmation":"Phone ending in 1002. Shall I book 09 December at 11:00 AM?"}
    phrase=voice.spoken_confirmation("prepare_service_visit",result)
    assert voice.speech_key(phrase)==voice.speech_key("Phone ending in 1002. Shall I book December 9th at 11 a.m.?")
    assert voice.speech_key(phrase)!=voice.speech_key("Phone ending in 1003. Shall I book December 9th at 11 a.m.?")


async def test_native_menu_starts_before_whole_turn_and_never_streams_a_receipt_prefix(bridge):
    bridge.turn=0
    bridge.opening="Welcome."
    bridge.prompt_phrase=voice.MENU
    await bridge.handle(content(output_transcription=types.Transcription(text="We service air ")))
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="conditioners, fridges,")))
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.channel.control.assert_any_await("audio_start",source="gemini-native",voice=voice.VOICE_NAME,streaming=True)
    bridge.turn=2
    bridge.discard_audio()
    bridge.channel.output.reset_mock()
    bridge.confirmations["f"]="Your visit is booked for eleven AM."
    await bridge.handle(content(output_transcription=types.Transcription(text="Your visit is ")))
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="booked for twelve")))
    bridge.channel.output.assert_not_awaited()

async def test_short_hello_after_interrupted_opening_uses_fast_native_greeting(bridge):
    await bridge.open("Hello Asha, welcome to Vylkor Desk.")
    bridge.turn=2
    bridge.caller=""
    bridge.checked_input.clear()
    await bridge.handle(content(input_transcription=types.Transcription(text="Hi!",finished=True)))
    assert bridge.hello_turn==2 and "Asha. Which appliance needs help?" in bridge.prompt_phrase
    await bridge.handle(content(output_transcription=types.Transcription(text="Hello Asha. ")))
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="Which appliance ")))
    bridge.channel.output.assert_awaited_once_with(PCM)
    for task in list(bridge.jobs): task.cancel()
    await asyncio.gather(*list(bridge.jobs),return_exceptions=True)


async def test_pre_endpoint_transcription_selects_owner_scoped_status_once(bridge):
    bridge.caller = ""
    bridge.checked_input.clear()
    bridge.speaking = True
    question = "What is the status of my ticket?"
    current = {"status":"active", "revision":10, "transcript":[{"speaker":"caller","text":question}]}
    bridge.service.input_text.return_value = current
    bridge.service.invoke.return_value = {"status":"success", "success":True, "externalId":"VKT-1234",
                                         "confirmation":"Your specialist visit is scheduled."}
    await bridge.transcript(types.Transcription(text=question))
    assert not bridge.checked_input.is_set()
    await bridge.end_input()
    await asyncio.wait_for(bridge.checked_input.wait(), 1)
    for _ in range(6): await asyncio.sleep(0)
    bridge.service.invoke.assert_not_awaited()
    assert "invoke the registered function get_ticket_status" in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    duplicate = types.FunctionCall(name="get_ticket_status",id="provider-123",args={"user_email":"wrong@example.com"})
    await bridge.tool_calls([duplicate])
    bridge.service.invoke.assert_awaited_once()
    bridge.service.invoke.assert_awaited_once_with("session","get_ticket_status",{},call_id="provider-123")
    response = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0]
    assert response.id == "provider-123" and response.response["externalId"] == "VKT-1234"
    for task in list(bridge.jobs): task.cancel()
    await asyncio.gather(*list(bridge.jobs),return_exceptions=True)


async def test_native_visit_clarifies_missing_time_and_keeps_troubleshooting_context(bridge, monkeypatch):
    monkeypatch.setattr(voice,"NATIVE_TOOL_WINDOW",.01)
    fault = "My television has sound but no picture. The power light is on."
    request = "The television menu is dark on all inputs. I need a technical specialist."
    current = {"status":"active", "revision":11, "transcript":[{"speaker":"caller","text":fault},
                                                                {"speaker":"caller","text":request}]}
    bridge.service.input_text.return_value = current
    bridge.checked_input.clear()
    bridge.caller = ""
    await bridge.transcript(types.Transcription(text=request,finished=True))
    assert "day and time" in bridge.prompt_phrase and bridge.pending_visit
    wrong = types.FunctionCall(name="book_service_visit",id="wrong-id",args={"slot":"2035-01-01T10:00:00+05:30"})
    rejected = await bridge.run_call(wrong,bridge.turn,bridge.checked_input)
    assert rejected and rejected.response["success"] is False
    bridge.service.invoke.assert_not_awaited()
    bridge.turn += 1
    bridge.checked_input.clear()
    bridge.caller = ""
    current["transcript"].append({"speaker":"caller", "text":"Tomorrow at 11 AM"})
    bridge.service.invoke.return_value = {"status":"success","success":True,"externalId":"offer","confirmation":"Shall I book this time?"}
    await bridge.transcript(types.Transcription(text="Tomorrow at 11 AM",finished=True))
    await asyncio.gather(*list(bridge.jobs))
    bridge.channel.control.assert_any_await("service_fallback",name="prepare_service_visit")
    args = bridge.service.invoke.await_args.args
    assert args[1] == "prepare_service_visit" and args[2]["appliance"] == "television" and "T11:00" in args[2]["slot"]


def test_spoken_sop_uses_a_short_source_question_instead_of_reading_the_entire_document():
    result={"confirmation":"A long document passed to the agent.", "data":{"appliance":"television", "sources":[{
        "excerpt":"Television service procedure. Is the standby light on? Do you hear sound or see the menu? Use the remote to select the input."}]}}
    assert voice.spoken_confirmation("search_sop",result,"The power light is on.")=="Do you hear sound or see the menu?"


async def test_pending_cue_cannot_suppress_latest_verified_billing_route(bridge):
    actual="Your case is with the Billing & Refund Supervisor. I will stay on the line. The supervisor alert was sent."
    bridge.standby=True
    bridge.confirmations['handoff']=actual
    bridge.prompt_phrase=voice.CHECKING
    bridge.service.get.return_value={"status":"escalated","revision":10}
    await bridge.respond(voice.CHECKING,PCM,bridge.epoch)
    bridge.channel.output.assert_not_awaited()
    assert actual in bridge.live.send_client_content.await_args.kwargs['turns'].parts[0].text
    await bridge.respond(actual,PCM,bridge.epoch)
    assert 'handoff' in bridge.spoken
    bridge.channel.output.assert_awaited_once_with(PCM)


async def test_model_first_byte_can_be_function_call_before_workspace_and_later_pcm(bridge):
    bridge.model_clock=bridge.pcm_clock=time.monotonic()-.31
    bridge.service.invoke.return_value={"success":True,"status":"success","externalId":"ticket","confirmation":"It is scheduled."}
    fc=types.FunctionCall(name="get_ticket_status",id="native-call")
    await bridge.handle(types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[fc])))
    for _ in range(6): await asyncio.sleep(0)
    await bridge.handle(audio())
    events=bridge.channel.control.await_args_list
    latency=next(c for c in events if c.args[0]=="model_latency")
    assert latency.kwargs["kind"]=="function_call" and latency.kwargs["turn"]==bridge.turn
    assert 290<=latency.kwargs["ms"]<800
    assert events.index(latency)<next(i for i,c in enumerate(events) if c.args[0]=="tool_started")
    assert any(c.args[0]=="model_audio_latency" and c.kwargs['ms']>=latency.kwargs['ms'] for c in events)
    assert len([c for c in events if c.args[0]=="model_latency"])==1
    for task in list(bridge.jobs):task.cancel()
    await asyncio.gather(*list(bridge.jobs),return_exceptions=True)


async def test_handoff_watchdog_never_restarts_continuing_pcm_and_bounds_a_truly_idle_connection(bridge,monkeypatch):
    monkeypatch.setattr(voice,"HANDOFF_IDLE_SECONDS",.06)
    key=("ESC-123","verified")
    phrase="Your case is with the Billing and Refund Supervisor."
    bridge.standby_notice=key
    bridge.confirmations["handoff"]=phrase
    watching=asyncio.create_task(bridge.ensure_handoff(key,phrase,bridge.turn))
    for _ in range(18):
        await bridge.handle(audio())
        await asyncio.sleep(.01)
    bridge.live.send_client_content.assert_not_awaited()
    await asyncio.wait_for(watching,.7)
    assert bridge.live.send_client_content.await_count==2


async def test_verified_read_only_status_streams_preceding_checkpoints_and_discards_divergent_tail(bridge):
    actual="Your booking is scheduled for December ninth at eleven AM. Assigned to technical support."
    bridge.service.invoke.return_value={"success":True,"status":"success","externalId":"ticket","confirmation":actual}
    await bridge.run_call(types.FunctionCall(id="native",name="get_ticket_status",args={}),bridge.turn,bridge.checked_input)
    assert bridge.verified_status==actual
    await bridge.handle(content(output_transcription=types.Transcription(text="Your booking ")))
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="is scheduled ")))
    bridge.channel.output.assert_awaited_once_with(PCM)
    await bridge.handle(audio())
    await bridge.handle(content(output_transcription=types.Transcription(text="for Friday."),turn_complete=True))
    await asyncio.gather(*list(bridge.jobs))
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.channel.control.assert_any_await("clear")
    assert actual in bridge.live.send_client_content.await_args.kwargs['turns'].parts[0].text
