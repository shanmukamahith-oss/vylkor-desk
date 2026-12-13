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


@pytest.mark.parametrize(("words", "expected"), [
    ("Like tomorrow or tonight? I mean, today evening 7:00 works best for me.", "2026-12-13T19:00"),
    ("రేపు సాయంత్రం 5:00 కి చేయండి ప్లీజ్.", "2026-12-14T17:00"),
    ("రేపు మధ్యాహ్నం 12:00 కి ఎలా ఉంటుంది?", "2026-12-14T12:00"),
    ("నాకు రేపు పొద్దున 10:00 కి స్లాట్ బుక్ చెయ్.", "2026-12-14T10:00"),
    ("2026-12-14 10:00", "2026-12-14T10:00"),
])
def test_real_appointment_requests_and_ist_iso(words, expected):
    assert visit_slot(words, date(2026, 12, 13)) == expected + ":00+05:30"


@pytest.mark.parametrize(("label", "canonical"), [("fan","air cooler and fans"),("ceiling fan","air cooler and fans"),
                                                 ("AC","AC"),("fridge","refrigerator")])
def test_appliance_aliases_at_schema_boundary(label, canonical):
    from vylkor_mcp import validated
    args = validated("book_service_visit", {"slot":"2099-01-01 10:00", "appliance":label}, "session")
    assert args["slot"] == "2099-01-01T10:00:00+05:30" and args["appliance"] == canonical


@pytest.mark.parametrize("ending", ["Model E4", "Room 3", "Ticket #11", "வி3", "వి3", "वी३", "మోడల్ 12"])
def test_reference_digits_cannot_retime_an_appointment(ending):
    assert visit_slot(f"Friday, December 18 morning 10:00. {ending}.", date(2026, 12, 13)) == "2026-12-18T10:00:00+05:30"
    assert visit_slot(f"Friday, December 18 morning. {ending}.", date(2026, 12, 13)) is None


@pytest.mark.parametrize("line", ["Book Friday at 10am and 11am", "Friday morning 9:00, 10:00",
                                  "Friday morning 10 and 11:30"])
def test_conflicting_service_times_need_a_selection(line):
    assert visit_slot(line, date(2026, 12, 13)) is None
