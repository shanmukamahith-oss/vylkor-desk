from datetime import date

import pytest

from backend.text_intent import intent, visit_slot


@pytest.mark.parametrize("utterance", [
    "Wednesday, December ninth at eleven in the morning.",
    "December 9th, 2026 at 11 a. m. India time",
    "Ninth of December at eleven AM", "December 9 at 11am",
    "Wednesday at 11 AM", "2026-12-09T05:30:00Z",
])
def test_spoken_appointment_time(utterance):
    assert visit_slot(utterance, date(2026, 12, 6)) == "2026-12-09T11:00:00+05:30"


@pytest.mark.parametrize("utterance", [
    "December 9th in the morning", "December ninth at eleven",
    "2026-12-09 in the evening", "February thirtieth at 10 AM",
    "Thursday December ninth at eleven AM",
])
def test_missing_or_inconsistent_slot_needs_clarification(utterance):
    assert visit_slot(utterance, date(2026, 12, 6)) is None


def test_spoken_lookup_and_appointment_are_distinct_intents():
    doc = {"transcript":[{"speaker":"caller","text":"My television has no picture."}]}
    for prompt in ("What happened to my latest appointment?", "My service request status?",
                   "Meri complaint ka status kya hai?", "En ticket oda status enna?"):
        assert intent(doc, prompt)[0] == "get_ticket_status"
    assert intent(doc, "Check ticket VKT-ABC123.")[1] == {"ticket_id":"VKT-ABC123"}
    assert intent(doc, "Please book my appointment.")[0] != "get_ticket_status"
    assert intent(doc, "Change my appointment please.")[0] is None


def test_spoken_minutes_and_negative_diagnostic_answer():
    assert visit_slot("Wednesday at eleven thirty-five in the morning", date(2026, 12, 6)) == "2026-12-09T11:35:00+05:30"
    doc = {"transcript":[{"speaker":"caller","text":"My TV has no display."}]}
    assert intent(doc, "I don't see a picture. I need a specialist.")[3]
    assert intent(doc, "Don't book a specialist.")[3] == ""
