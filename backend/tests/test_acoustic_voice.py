from datetime import date
from unittest.mock import AsyncMock

import pytest

from backend import voice
from backend.text_intent import appliance_in, intent, visit_slot


@pytest.mark.parametrize("utterance",[
    "Mera AC cooling nahi kar raha, kal subah 10 baje bhej do",
    "मेरा एसी कूलिंग नहीं कर रहा, कल सुबह दस बजे भेज दो।",
    "En AC cool aagala, nalaikku kaalaila 10 manikku technician anuppunga",
    "என் ஏசி கூல் ஆகல, நாளைக்கு காலைல பத்து மணிக்கு டெக்னீஷியன் அனுப்புங்க.",
])
def test_codeswitched_intent_keeps_diagnostics_before_booking(utterance):
    assert visit_slot(utterance, date(2026,12,6)) == "2026-12-07T10:00:00+05:30"
    action, _, question, pending = intent({"transcript":[{"speaker":"caller","text":utterance}]},utterance)
    assert action is None and pending and "indoor unit" in question


async def test_automatic_vad_uses_audio_and_stream_end_without_manual_markers():
    b=voice.Bridge(AsyncMock(), "one", AsyncMock(), AsyncMock(), "TANGLISH", automatic_vad=True)
    await b.audio_in(b"\x10\x08"*320)
    for _ in range(14):
        await b.audio_in(bytes(640))
    assert not b.speaking
    await b.audio_in(b"\x12\x08"*320)
    await b.end_input()
    events=[set(call.kwargs) for call in b.live.send_realtime_input.await_args_list]
    assert {"activity_start"} not in events and {"activity_end"} not in events
    assert events.count({"audio_stream_end"}) == 1
    assert {"audio"} in events
    for task in b.jobs:
        task.cancel()


async def test_no_appliance_in_tamil_requests_a_spoken_clarification():
    service, channel, live = AsyncMock(), AsyncMock(), AsyncMock()
    bridge = voice.Bridge(service, "case", channel, live, "TANGLISH", automatic_vad=True)
    bridge.turn = 1
    bridge.caller = "கூல் ஆகல. நாளைக்கு காலைல 10 மணிக்கு டெக்னீஷியன் அனுப்புங்க."
    snapshot = {"status": "active", "transcript": [{"speaker": "caller", "text": bridge.caller}]}
    bridge.input_snapshot = snapshot
    service.get.return_value = snapshot
    service.input_text.return_value = snapshot
    await bridge.finalize_input(1, bridge.input_version, settled=True)
    assert bridge.safe_question == "எந்த மெஷின்ல பிரச்சனை?"
    assert bridge.pending_visit == bridge.caller
    live.send_client_content.assert_awaited_once()
    await bridge.respond(bridge.safe_question, bytes(960), bridge.epoch)
    channel.output.assert_awaited_once()
    service.agent_text.assert_awaited_once_with("case", "எந்த மெஷின்ல பிரச்சனை?")
    service.invoke.assert_not_awaited()

@pytest.mark.parametrize("text", [
    "Vylkor Deskएसी कूलिंग नहीं कर रहा।",
    "என்AC கூல் ஆகல.",
])
def test_appliance_across_adjacent_asr_scripts(text):
    assert appliance_in(text) == "AC"
    assert appliance_in("packet") is None
