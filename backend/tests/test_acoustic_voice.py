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


async def test_automatic_vad_forwards_speech_pauses_and_breaths_unchanged():
    b = voice.Bridge(AsyncMock(), "one", AsyncMock(), AsyncMock(), "TANGLISH")
    frames = [b"\x10\x08" * 320] + [bytes(640)] * 32 + [b"\x12\x08" * 320]
    for frame in frames:
        await b.audio_in(frame)
    assert [c.kwargs["audio"].data for c in b.live.send_realtime_input.await_args_list] == frames
    b.channel.control.assert_not_awaited()


async def test_incomplete_tamil_request_keeps_caller_words_without_injected_spoken_response():
    from google.genai import types
    desk, channel, live = AsyncMock(), AsyncMock(), AsyncMock()
    b = voice.Bridge(desk, "case", channel, live, "TANGLISH")
    said = "கூல் ஆகல. நாளைக்கு காலைல 10 மணிக்கு டெக்னீஷியன் அனுப்புங்க."
    await b.transcription(types.Transcription(text=said, finished=True))
    await b.turn.save
    desk.input_text.assert_awaited_once_with("case", said, b.turn.id, wait_dispatch=False)
    assert b.lang == "ta"
    desk.invoke.assert_not_awaited()
    live.send_client_content.assert_not_awaited()
    channel.output.assert_not_awaited()


@pytest.mark.parametrize("text", [
    "Vylkor Deskएसी कूलिंग नहीं कर रहा।",
    "என்AC கூல் ஆகல.",
])
def test_appliance_across_adjacent_asr_scripts(text):
    assert appliance_in(text) == "AC"
    assert appliance_in("packet") is None
