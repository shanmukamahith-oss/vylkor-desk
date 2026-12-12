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
    assert f"refunds above {8750 if vertex else 5000} rupees" in system
    tools = {f["name"]: f for f in setup["tools"][0]["functionDeclarations"]}
    assert tools["book_service_visit"]["behavior"] == "NON_BLOCKING"
    assert "send_receipt" not in tools and "prepare_service_visit" in tools and "get_ticket_status" in tools
    socket.recv.return_value = b'{}'
    with pytest.raises(RuntimeError, match="did not acknowledge"):
        async with voice._connect_gemini("AUTO", {}):
            pass


async def test_one_complete_personal_welcome_without_a_service_catalog(bridge):
    bridge.turn = 0
    first = voice.greeting({"customerProfile": PROFILE})
    await bridge.open(first)
    assert "Asha" in first and "appliance" in first
    await generation(bridge, first)
    bridge.live.send_client_content.assert_awaited_once()
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.channel.control.assert_any_await("audio_start", source="gemini-native", voice="Kore",
                                            text=first, bytes=len(PCM))


async def test_unsupported_action_claim_prompts_a_useful_diagnostic_question(bridge):
    bridge.caller = "My AC has stopped cooling and the remote sensors do not work."
    await generation(bridge, "The technician is booked for 10 AM.")
    bridge.channel.output.assert_not_awaited()
    bridge.service.invoke.assert_not_awaited()
    phrase = voice.next_question(bridge.caller, {})
    assert "remote" in phrase and phrase in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    await generation(bridge, phrase)
    bridge.channel.output.assert_awaited_once_with(PCM)


@pytest.mark.parametrize("text", [
    "Have you checked the batteries in the remote?",
    "I have a question about the sensor. Does the indoor unit beep?",
    "I can book a visit if you would like. When is convenient?",
])
async def test_conversational_questions_do_not_imply_a_failed_transaction(bridge, text):
    await generation(bridge, text)
    bridge.live.send_client_content.assert_not_awaited()
    bridge.service.invoke.assert_not_awaited()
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
    assert bridge.channel.output.await_count > 0  # Only the neutral holding cue has played.
    bridge.channel.output.reset_mock()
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
    assert bridge.channel.output.await_count > 0
    bridge.channel.output.reset_mock()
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
    bridge.checked_input.set()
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
    bridge.checked_input.set()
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
    assert bridge.channel.output.await_count > 0
    bridge.channel.output.reset_mock()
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


async def test_provider_generation_complete_before_asr_cannot_clip_opening(bridge):
    bridge.turn = 0
    phrase = voice.greeting({"customerProfile": PROFILE})
    await bridge.open(phrase)
    await bridge.handle(content(output_transcription=types.Transcription(text="Hello Asha, welcome to Vylkor ")))
    await bridge.handle(audio())
    await bridge.handle(content(generation_complete=True))
    await asyncio.sleep(0)
    bridge.channel.output.assert_not_awaited()
    await bridge.handle(content(output_transcription=types.Transcription(text=phrase.split("Vylkor ", 1)[1])))
    await bridge.handle(content(turn_complete=True))
    await asyncio.gather(*list(bridge.jobs))
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.service.agent_text.assert_awaited_once_with("session", phrase)
    bridge.live.send_client_content.assert_awaited_once()


async def test_neutral_menu_streams_only_matching_speech_checkpoints(bridge):
    bridge.turn = 0
    await bridge.open(voice.greeting({"customerProfile": PROFILE}))
    bridge.text = ["Hello ", "Asha, welcome to Vylkor Desk! "]
    bridge.buffer.extend(PCM)
    await bridge.opening_prefix()
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.text.append("Your booking is confirmed.")
    bridge.buffer.extend(PCM)
    await bridge.opening_prefix()
    bridge.channel.output.assert_awaited_once_with(PCM)


async def test_mutation_receipt_waits_for_full_utterance_even_with_two_matching_prefixes(bridge):
    bridge.turn = 0
    await bridge.open(voice.greeting({"customerProfile": PROFILE}))
    bridge.prompt_phrase = "Your technician visit has been booked for tomorrow."
    bridge.text = ["Your technician ", "visit has been booked"]
    bridge.buffer.extend(PCM)
    await bridge.opening_prefix()
    bridge.channel.output.assert_not_awaited()


async def test_hello_yields_one_native_answer_and_cannot_release_a_greeting_suffix(bridge):
    phrase = voice.greeting({"customerProfile": PROFILE})
    bridge.opening = phrase
    bridge.turn = 2
    bridge.caller = "Hello."
    await generation(bridge, "Desk.")
    await generation(bridge, "Hello! Which appliance needs help?")
    await generation(bridge, "I can help with air conditioners, televisions, and more.")
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.live.send_client_content.assert_not_awaited()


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
    assert bridge.channel.output.await_count > 0
    bridge.channel.output.reset_mock()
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


def test_v2_opening_waits_for_provider_and_browser_audio_readiness(monkeypatch):
    desk = Desk(MemoryStore())
    session = asyncio.run(desk.create(customer_profile=PROFILE))
    app = FastAPI()
    app.include_router(voice.make_voice_router(desk))
    live = AsyncMock()

    @asynccontextmanager
    async def connection(dialect, context):
        yield live

    async def connected(bridge):
        await bridge.channel.control("opening_requested")
        await bridge.channel.next_input()
        for task in list(bridge.jobs):
            task.cancel()
        await asyncio.gather(*list(bridge.jobs), return_exceptions=True)

    monkeypatch.setattr(voice, "identity_from_connection", AsyncMock(return_value=PROFILE))
    monkeypatch.setattr(voice, "voice_configured", lambda: True)
    monkeypatch.setattr(voice, "_connect_gemini", connection)
    monkeypatch.setattr(voice.Bridge, "run", connected)
    with TestClient(app) as client, client.websocket_connect("/ws/voice", headers={"Origin":"http://testserver"}) as ws:
        ws.send_json({"type": "auth", "sessionId": session["id"], "token": session["accessToken"], "audioHandshake": 1})
        assert ws.receive_json()["type"] == "setup_complete"
        live.send_client_content.assert_not_awaited()
        ws.send_json({"type": "audio_ready"})
        assert ws.receive_json()["type"] == "ready"
        assert ws.receive_json()["type"] == "opening_requested"
        live.send_client_content.assert_awaited_once()
        ws.send_json({"type":"stop"})


async def test_without_a_device_result_the_agent_cannot_invent_a_measurement(bridge):
    bridge.caller = "The remote sensor stopped working."
    await generation(bridge, "Your coil temperature is 12 degrees.")
    bridge.service.invoke.assert_not_awaited()
    bridge.channel.output.assert_not_awaited()


async def test_actual_offline_tool_error_gets_a_specific_spoken_response(bridge):
    bridge.service.invoke.side_effect = RuntimeError("offline")
    fc = types.FunctionCall(id="offline-result", name="diagnose_or_reset_appliance",
                            args={"appliance":"AC", "operation":"diagnose"})
    await bridge.tool_calls([fc])
    bridge.service.invoke.assert_awaited_once()
    result = bridge.live.send_tool_response.await_args.kwargs["function_responses"][0]
    assert result.id == fc.id and result.response["status"] == "error"
    assert "display" in result.response["spokenConfirmation"]


async def test_no_tool_runs_before_a_caller_utterance(bridge):
    bridge.turn = 0
    result = await bridge.run_call(types.FunctionCall(id="too-early", name="get_warranty", args={}),
                                   bridge.turn, bridge.checked_input)
    assert result and result.response["deferred"] and "spokenConfirmation" not in result.response
    assert not bridge.attempted and not bridge.confirmations
    bridge.service.invoke.assert_not_awaited()

async def test_ordinary_answer_cannot_switch_the_callers_appliance(bridge):
    bridge.caller = "Can you help me fix my air conditioner?"
    await generation(bridge, "I'm sorry your dishwasher is giving you trouble. Is it filling with water?")
    bridge.channel.output.assert_not_awaited()
    question = voice.next_question(bridge.caller, {})
    assert question in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text


async def test_automatic_noise_cannot_erase_a_checked_turn_or_its_receipt_during_storage_latency(bridge):
    bridge.automatic_vad = True
    bridge.turn = 0
    store_started, store_finished = asyncio.Event(), asyncio.Event()
    async def slow_store(_sid, phrase, **kwargs):
        store_started.set()
        await store_finished.wait()
        return {"status":"active", "revision":2, "transcript":[{"speaker":"caller","text":phrase}]}
    bridge.service.input_text.side_effect = slow_store
    heard = asyncio.create_task(bridge.transcript(types.Transcription(text="Hello.", finished=True)))
    await store_started.wait()
    for _ in range(48):
        await bridge.audio_in(b"\x00\x08"*320)
        await bridge.audio_in(bytes(640))
    store_finished.set()
    await heard
    assert bridge.turn == 1 and bridge.checked_input.is_set() and bridge.caller == "Hello."
    await generation(bridge,"Hello! Which appliance needs help?")
    bridge.channel.output.assert_awaited_once_with(PCM)
    bridge.channel.control.reset_mock()
    bridge.confirmations["receipt"] = "I checked your service record and found no current reading."
    await bridge.audio_in(b"\x00\x08"*320)
    assert bridge.confirmations["receipt"] and bridge.turn == 1
    assert not any(c.args == ("clear",) for c in bridge.channel.control.await_args_list)


async def test_discarded_provider_activity_is_recovered_without_repeating_a_business_action(bridge):
    bridge.automatic_vad = True
    bridge.attempted = True
    bridge.confirmations["diag"] = "No current sensor reading is available. Does the unit beep?"
    now = time.monotonic()
    bridge.reply_due = now - 25
    bridge.last_model_activity = now - .1
    bridge.muted_generation = True
    await bridge.recover_reply(now)
    assert not bridge.muted_generation and bridge.recovery_attempts == 1
    assert bridge.confirmations["diag"] in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    bridge.service.invoke.assert_not_awaited()
    await generation(bridge,bridge.confirmations["diag"])
    await bridge.recover_reply(now+25)
    bridge.live.send_client_content.assert_awaited_once()
    bridge.channel.output.assert_awaited_once_with(PCM)


async def test_new_recognized_input_starts_another_turn_after_actual_response(bridge):
    bridge.automatic_vad = True
    bridge.turn = 0
    await bridge.transcript(types.Transcription(text="Hello.", finished=True))
    await generation(bridge, "Hello! Which appliance needs help?")
    await bridge.audio_in(b"\x00\x08"*320)
    assert bridge.turn == 1
    await bridge.transcript(types.Transcription(text="My air conditioner is not cooling.", finished=True))
    assert bridge.turn == 2 and bridge.caller == "My air conditioner is not cooling."
    await generation(bridge, "I'm sorry your AC isn't cooling. Is the remote display on?")
    assert bridge.channel.output.await_count == 2


async def test_tool_generation_boundary_cannot_split_a_trailing_transcription_or_erase_its_receipt(bridge):
    bridge.automatic_vad = True
    bridge.turn = 0
    await bridge.transcript(types.Transcription(text="The cooling and remote sensors are ", finished=False))
    bridge.attempted = True
    bridge.confirmations["diag"] = "There is no current sensor reading. Does the indoor unit beep?"
    await bridge.handle(content(turn_complete=True))
    await bridge.handle(content(interrupted=True))
    await bridge.transcript(types.Transcription(text="not working.", finished=True))
    assert bridge.turn == 1 and bridge.caller == "The cooling and remote sensors are not working."
    await generation(bridge,bridge.confirmations["diag"])
    bridge.channel.output.assert_awaited_once_with(PCM)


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


async def test_tapped_appliance_enters_same_session_and_prompts_kore(bridge):
    bridge.service.select_menu.return_value = {"revision": 8, "status": "active", "transcript": []}
    await bridge.customer_control("menu_select", b'{"option": "1","appliance":"AC"}')
    bridge.service.select_menu.assert_awaited_once_with("session", "1", appliance="AC", turn_id="voice-2", wait_dispatch=False)
    assert "AC" in bridge.live.send_client_content.await_args.kwargs["turns"].parts[0].text
    bridge.channel.control.assert_any_await("caller_turn")
    bridge.service.invoke.assert_not_awaited()


async def test_farewell_waits_until_its_native_pcm_has_been_sent(bridge):
    bridge.caller = "Thank you for the help, appreciate it, bye"
    bridge.checked_input.clear()
    bridge.service.input_text.return_value = {"revision": 10, "status": "active", "transcript": []}
    await bridge.finalize_input(bridge.turn, bridge.input_version, settled=True)
    assert bridge.closing and "goodbye" in bridge.closing
    bridge.channel.output.assert_not_awaited()
    await generation(bridge, bridge.closing)
    bridge.channel.output.assert_awaited_once_with(PCM)
    await asyncio.wait_for(bridge.crashed.wait(), 2)
    assert isinstance(bridge.failure, voice.CallEnded)
    bridge.channel.control.assert_any_await("ended", message="Call ended. Thank you for calling Vylkor Desk.")


async def test_partial_spoken_number_does_not_request_a_transfer(bridge):
    bridge.automatic_vad = True
    bridge.caller = "Option five"
    bridge.checked_input.clear()
    await bridge.finalize_input(bridge.turn, bridge.input_version)
    bridge.service.input_text.assert_not_awaited()
    bridge.service.select_menu.assert_not_awaited()
    bridge.channel.output.assert_not_awaited()


async def test_option_four_explicit_sensor_lookup_cannot_consume_the_next_troubleshooting_turn(bridge):
    bridge.menu_diagnostics = True
    bridge.execute_intent = AsyncMock()
    async def complete(text):
        await bridge.begin_caller_turn()
        bridge.caller = text
        bridge.input_version += 1
        bridge.service.input_text.return_value = {"status": "active", "revision": bridge.turn + 7,
            "transcript": [{"speaker": "caller", "text": text}]}
        await bridge.finalize_input(bridge.turn, bridge.input_version, settled=True)
        await asyncio.gather(*list(bridge.jobs))
    await complete("Please check the sensor readings on my AC.")
    bridge.execute_intent.assert_awaited_once_with(bridge.turn, "diagnose_or_reset_appliance",
                                                   {"appliance": "AC", "operation": "diagnose"})
    assert not bridge.menu_diagnostics
    await complete("My air conditioner is not cooling. I would like to try a quick external check with you.")
    assert bridge.execute_intent.await_count == 1
    assert "quick checks" in bridge.safe_question
