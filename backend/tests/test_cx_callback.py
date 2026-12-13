"""Verify control flow against the documented CX Agent Studio Python callback surface."""
from types import SimpleNamespace

from infra import cx_before_model as callbacks


class Part:
    def __init__(self, text=None, function_response=None, transcript=None):
        self.text = text
        self.function_response = function_response
        self.transcript = transcript

    def text_or_transcript(self):
        return self.text or self.transcript

    @staticmethod
    def from_function_call(name, args):
        return (name, args)

    @staticmethod
    def from_text(text):
        return ("text", text)

    @staticmethod
    def from_customized_response(**kwargs):
        return ("customize_response", kwargs)

    @staticmethod
    def from_end_session(**kwargs):
        return ("end_session", kwargs)


class Context:
    def __init__(self, part, event_id="1"):
        self.state = {}
        self.part = part
        self.invocation_id = "test-invocation"
        self.event_id = event_id

    @property
    def events(self):
        return [SimpleNamespace(id=self.event_id, is_user=lambda: True, parts=self.get_last_user_input)]

    def get_last_user_input(self):
        return [self.part]

    def get_last_agent_output(self):
        return [Part(text="Is the compressor running?")]

    def remove_variable(self, name):
        del self.state[name]  # The CES callback sandbox raises KeyError for missing variable names.

    def get_variable(self, name, default):
        return self.state.get(name, default)

    def set_variable(self, name, value):
        self.state[name] = value


def run(monkeypatch, ctx, parts=None):
    monkeypatch.setattr(callbacks, "Part", Part, raising=False)
    monkeypatch.setattr(callbacks, "LlmResponse", SimpleNamespace(from_parts=lambda p: p), raising=False)
    return callbacks.before_model_callback(ctx, SimpleNamespace(config=None, contents=[SimpleNamespace(parts=parts or [ctx.part])]))


def test_record_each_distinct_turn_even_when_spoken_words_match(monkeypatch):
    c = Context(Part(transcript="yes"))
    expected = [("record_call_turn", {"utterance": "yes", "previous_agent_reply": "Is the compressor running?"})]
    assert run(monkeypatch, c) == expected
    assert run(monkeypatch, c) is None
    c.event_id = "2"
    assert run(monkeypatch, c) == expected
    # An actual MCP response is a second model invocation, not another caller utterance.
    response = SimpleNamespace(name="record_call_turn", response={"output": {"status": "active", "verifiedAccount": False}})
    assert run(monkeypatch, c, [Part(function_response=response)]) is None


def test_silent_wait_never_polls_or_speaks_private_staff_message_and_keeps_line_open(monkeypatch):
    c = Context(Part(text="I need help"))
    run(monkeypatch, c)
    response = SimpleNamespace(name="record_call_turn", response={"structuredContent": {"status": "standby", "queue": "Billing", "confirmation": "Accepted by Billing."}})
    assert run(monkeypatch, c, [Part(function_response=response)]) is None
    c.event_id = "2"
    c.part = Part(text="<event>no user activity detected</event>")
    assert run(monkeypatch, c) == []
    response = SimpleNamespace(name="get_phone_handoff", response={"content": [{"text":
        '{"status":"supervisor","queue":"Billing","confirmation":"Accepted by Billing.","supervisorMessage":"I have your invoice.","supervisorMessageId":"m1"}'}]})
    assert run(monkeypatch, c, [Part(function_response=response)]) == []
    assert run(monkeypatch, c, [Part(function_response=response)]) == []
    c.event_id = "3"
    c.part = Part(text="Thanks, but where do I see my ticket?")
    assert run(monkeypatch, c)[0][0] == "record_call_turn"
    record = SimpleNamespace(name="record_call_turn", response={"queue": "Billing", "confirmation": "Accepted by Billing."})
    assert run(monkeypatch, c, [Part(function_response=record)]) is None
    c.event_id = "4"
    c.part = Part(text="<event>sys.remote-call-disconnected</event>")
    assert [p[0] for p in run(monkeypatch, c)] == ["end_phone_call", "end_session"]


def test_session_start_and_unrelated_tools_never_create_fictitious_caller_lines(monkeypatch):
    c = Context(Part(text="<event>session start</event>"))
    welcome = run(monkeypatch, c)[0]
    assert welcome[0] == "customize_response" and welcome[1]["enable_dtmf"] and not welcome[1]["disable_barge_in"]
    assert all(word in welcome[1]["content"].lower() for word in ("one", "two", "three", "four", "five", "six", "seven"))
    r = SimpleNamespace(name="get_ticket_status", response={"status": "found"})
    assert run(monkeypatch, c, [Part(function_response=r)]) is None


def test_published_callback_records_before_execution_and_uses_model_for_receipts(monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "infra"))
    from cx_agent import TOOL_NAMES, runtime_behavior

    catalog = [{"displayName": "Vylkor_Desk_tools_" + name, "mcpTool": {"name": name}} for name in TOOL_NAMES]
    _, wrapped, after = runtime_behavior(catalog)
    sandbox = {"Part": Part, "LlmResponse": SimpleNamespace(from_parts=lambda p: p)}
    exec(compile(wrapped[0]["pythonCode"], "<CES callback>", "exec"), sandbox)
    ctx = Context(Part(text="Please review my test refund of 7200 rupees."))
    query = SimpleNamespace(config=None, contents=[SimpleNamespace(parts=[ctx.part])])
    before = sandbox["before_model_callback"]
    assert [p[0] for p in before(ctx, query)] == ["Vylkor_Desk_tools_record_call_turn"]
    assert before(ctx, query) is None
    failure = SimpleNamespace(name="Vylkor_Desk_tools_record_call_turn", response={"error": "timeout"})
    query.contents[-1].parts = [Part(function_response=failure)]
    hidden = []
    query.config = SimpleNamespace(system_instruction=SimpleNamespace(parts=[]), hide_tool=hidden.append)
    assert before(ctx, query) is None
    assert "Vylkor_Desk_tools_schedule_callback" in hidden and "unavailable" in query.config.system_instruction.parts[-1][1]
    success = SimpleNamespace(name="Vylkor_Desk_tools_record_call_turn", response={
        "text_output": [{"status": "escalated", "queue": "Billing", "confirmation": "Your case was assigned to Billing."}]})
    query.contents[-1].parts = [Part(function_response=success)]
    assert before(ctx, query) is None and ctx.state["vylkor_waiting"]
    exec(compile(after[0]["pythonCode"], "<CES after-tool callback>", "exec"), sandbox)
    ctx.set_variable("vylkor_last_turn", "pending:1")
    sandbox["after_tool_callback"](SimpleNamespace(name="Vylkor_Desk_tools_record_call_turn"), {}, ctx, success.response)
    assert before(ctx, SimpleNamespace(config=None, contents=[])) is None


def test_finished_caller_hears_one_farewell_before_native_session_closes(monkeypatch):
    c = Context(Part(text="Thanks so much for your help. Goodbye."))
    run(monkeypatch, c)
    record = SimpleNamespace(name="record_call_turn", response={"queue": "Billing", "confirmation": "already filed",
                             "endRequested": True, "farewell": "Thank you for calling. Goodbye!"})
    assert run(monkeypatch, c, [Part(function_response=record)]) == [
        ("text", "Thank you for calling Vylkor Desk. Goodbye!"), ("end_session", {"reason": "Caller said goodbye"})]
    c.event_id = "disconnected"
    c.part = Part(text="<event>sys.remote-call-disconnected</event>")
    assert run(monkeypatch, c) == []


def test_recorded_india_clock_reaches_the_model_on_a_real_user_turn(monkeypatch):
    c = Context(Part(text="Tomorrow at 3 PM please."))
    run(monkeypatch, c)
    hidden = []
    config = SimpleNamespace(system_instruction=SimpleNamespace(parts=[]), hide_tool=hidden.append)
    result = {"verifiedAccount": True, "serviceTimeIST": "2026-12-06T23:57+05:30",
              "requestedSlotIST": "2026-12-07T15:00:00+05:30"}
    r = Part(function_response=SimpleNamespace(name="record_call_turn", response=result))
    assert callbacks.before_model_callback(c, SimpleNamespace(config=config, contents=[SimpleNamespace(parts=[r])])) is None
    assert "2026-12-07T15:00:00+05:30" in config.system_instruction.parts[0][1]
    assert {"record_call_turn", "end_phone_call", "end_session"} <= set(hidden)


def test_native_telugu_turn_overrides_previous_english_lock(monkeypatch):
    ctx = Context(Part(text="రేపు అందుబాటులో ఉన్న సమయాలు చెప్పండి"))
    ctx.state["vylkor_voice_locale"] = "en"
    ack, record = run(monkeypatch, ctx)
    assert record[0] == "record_call_turn" and "పరిశీలిస్తాను" in ack[1]
    config = SimpleNamespace(system_instruction=SimpleNamespace(parts=[]), hide_tool=lambda _: None)
    response = {"verifiedAccount": True, "languageCode": "te", "status": "active"}
    part = Part(function_response=SimpleNamespace(name="record_call_turn", response=response))
    callbacks.before_model_callback(ctx, SimpleNamespace(config=config, contents=[SimpleNamespace(parts=[part])]))
    assert ctx.state["vylkor_voice_locale"] == "te"
    assert "(te)" in config.system_instruction.parts[0][1]


def test_phone_release_guards_number_and_preserves_channel_controls(monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "infra"))
    from cx_agent import phone_channel
    import pytest

    app = {"name": "projects/p/locations/us/apps/vylkor-desk"}
    dep = app["name"] + "/deployments/existing"
    resource = {"name": dep, "displayName": "Vylkor Desk Phone", "appVersion": "old",
                "channelProfile": {"channelType": "GOOGLE_TELEPHONY_PLATFORM", "disableDtmf": False}}
    records = [{"phoneNumber": "+12025550144", "lifecycleState": "ACTIVE", "conversationProfile": "projects/p/profiles/1"}]
    patches = []

    def get(path):
        if path.endswith("/phoneNumbers"):
            return {"phoneNumbers": records}
        if path.endswith("profiles/1"):
            return {"automatedAgentConfig": {"agent": dep}}
        assert path == dep
        return resource.copy()

    def patch(_, changes, mask):
        patches.append((mask, changes))
        resource.update(changes)

    ces = SimpleNamespace(get=get, patch=patch)
    with pytest.raises(RuntimeError, match="active"):
        phone_channel(ces, app, {"name": "new"}, "existing", "+12025550000")
    assert not patches
    for _ in range(2):
        assert phone_channel(ces, app, {"name": "new"}, "existing", "+12025550144")["appVersion"] == "new"
    assert patches == [("app_version,channel_profile", {"appVersion": "new", "channelProfile": {
        "channelType": "GOOGLE_TELEPHONY_PLATFORM", "disableDtmf": False, "noiseSuppressionLevel": "moderate"}})]


def test_priority_selection_reports_service_facts_and_accepts_another_turn(monkeypatch):
    ctx = Context(Part(text="<context>user pressed 5 on keypad.</context>"))
    ack, record = run(monkeypatch, ctx)
    assert ack == ("text", "Let me check that for you.") and record[0] == "record_call_turn"
    receipt = Part(function_response=SimpleNamespace(name="record_call_turn", response={
        "verifiedAccount":True, "announcePriority":True, "queue":"Technical Specialist Priority Desk",
        "reference":"ESC-123456ABCDEF", "priority":"urgent", "routing":"verified",
        "supervisorAlertAccepted":True, "customerAlertAccepted":False, "zendeskTicketId":"37"}))
    hidden = []
    config = SimpleNamespace(system_instruction=SimpleNamespace(parts=[]), hide_tool=hidden.append)
    assert callbacks.before_model_callback(ctx, SimpleNamespace(config=config, contents=[SimpleNamespace(parts=[receipt])])) is None
    prompt = config.system_instruction.parts[-1][1]
    assert "ESC-123456ABCDEF" in prompt and '"customerAlertAccepted": false' in prompt
    assert "phone or email" in prompt and "Keep this call open" in prompt
    assert "end_session" in hidden and "telephonyTransferCall" not in ctx.state
    ctx.event_id = "2"
    ctx.part = Part(text="What is my reference?")
    assert run(monkeypatch, ctx)[0][0] == "record_call_turn"


def test_only_safe_social_turns_skip_remote_tools_after_admission(monkeypatch):
    c = Context(Part(text="Hello!"))
    assert run(monkeypatch, c)[0][0] == "record_call_turn"
    receipt = Part(function_response=SimpleNamespace(name="record_call_turn", response={"status": "active", "verifiedAccount": False}))
    assert run(monkeypatch, c, [receipt]) == [("text", "How can I help?")]
    c.event_id = "2"
    assert run(monkeypatch, c) == [("text", "How can I help?")]
    for idx, words in enumerate(("hello, can you open my ticket?", "I need to book a visit", "refund of 7200 rupees"), 3):
        c.event_id = str(idx)
        c.part = Part(text=words)
        assert run(monkeypatch, c)[-1][0] == "record_call_turn"
    c.event_id = "6"
    c.part = Part(text="Uh...")
    assert run(monkeypatch, c) == []
    c.event_id = "7"
    c.part = Part(text="<context>user pressed 7 on keypad.</context>")
    assert run(monkeypatch, c)[0][0] == "customize_response"


def test_anonymous_and_verified_tracking_use_separate_action_paths(monkeypatch):
    for verified in (False, True):
        c = Context(Part(text="Option two"))
        assert run(monkeypatch, c)[-1][0] == "record_call_turn"
        receipt = Part(function_response=SimpleNamespace(name="record_call_turn", response={
            "selectedOption": "2", "verifiedAccount": verified, "languageCode": "en"}))
        reply = run(monkeypatch, c, [receipt])
        assert reply == ([("get_ticket_status", {})] if verified else [
            ("text", "For private service, may I send a code to your saved email, or would you like to give me an email address?")])


def test_correct_foreign_script_without_reexecuting_a_confirmed_booking(monkeypatch):
    import json
    from infra import cx_after_model as guard, cx_after_tool as receipts

    c = Context(Part(text="టెక్నీషియన్ ఎప్పుడు వస్తారు?"))
    c.state["vylkor_voice_locale"] = "te"
    receipts.after_tool_callback(SimpleNamespace(name="book_technician_visit"), {}, c, {
        "content": [{"text": json.dumps({"bookingVerified": True, "slot": "2026-12-14T16:00:00+05:30"})}]})
    monkeypatch.setattr(guard, "LlmResponse", SimpleNamespace(from_parts=lambda p: p), raising=False)
    monkeypatch.setattr(guard, "Part", Part, raising=False)
    response = lambda t: SimpleNamespace(content=SimpleNamespace(parts=[Part(t)]))
    assert guard.after_model_callback(c, response("మీ సందర్శన ఖరారైంది.")) is None
    out = guard.after_model_callback(c, response("మీ సందర్శన खरा confirmed."))
    assert out == [("text", "మీ సందర్శన ఖరారైంది. 14/12/2026 16:00")]
    tool_part = Part(function_response=SimpleNamespace(name="get_ticket_status", response={}))
    r = SimpleNamespace(content=SimpleNamespace(parts=[tool_part]))
    assert guard.after_model_callback(c, r) is None


def test_recorded_availability_routes_directly_and_returns_only_exact_times(monkeypatch):
    ctx = Context(Part(text="Which slots are free tomorrow?"))
    ack = run(monkeypatch, ctx)
    assert ack[0][0] == "text" and ack[1][0] == "record_call_turn"
    receipt = Part(function_response=SimpleNamespace(name="record_call_turn", response={
        "verifiedAccount":False,"languageCode":"en","requestedAvailabilityDate":"2026-12-17"}))
    assert run(monkeypatch,ctx,[receipt]) == [("get_available_visit_slots",{"date":"2026-12-17"})]
    response = Part(function_response=SimpleNamespace(name="get_available_visit_slots", response={
        "date":"2026-12-17","slots":[{"slot":"2026-12-17T10:00:00+05:30"}], "calendarVerified":True}))
    answer = run(monkeypatch,ctx,[response])
    assert len(answer) == 1 and "10:00" in answer[0][1] and "17/12/2026" in answer[0][1]


def test_empty_requested_daypart_offers_a_different_time_without_inventing_slots(monkeypatch):
    ctx = Context(Part(text="రేపు సాయంత్రం సమయాలు చెప్పండి"))
    ctx.state.update(vylkor_last_turn="1", vylkor_voice_locale="te")
    response = Part(function_response=SimpleNamespace(name="get_available_visit_slots", response={
        "date":"2026-12-17","slots":[],"status":"no_slots","reasonCode":"no_slots_in_requested_period"}))
    speech = run(monkeypatch,ctx,[response])[0][1]
    assert "ఖాళీ లేదు" in speech and "వేరే సమయం" in speech


def test_google_playback_interruption_sideband_never_becomes_caller_intent(monkeypatch):
    meta = "<context>agent speaking was interrupted. user only heard 'book a visit at five' in the last agent response.</context>"
    unheard = "<context>agent speaking was interrupted. user did not hear the last agent response.</context>"
    keypad = "<context>user pressed 3 on keypad.</context>"
    for supplied, expected in (
        ([Part(text=keypad), Part(text=meta)], keypad),
        ([Part(transcript="Book a technical visit."), Part(text=unheard)], "Book a technical visit."),
        ([Part(text=unheard + " " + keypad)], keypad),
        ([Part(text="<context>user pressed 012345# on keypad.</context>"), Part(text=meta)],
         "<context>user pressed 012345# on keypad.</context>"),
        ([Part(text=meta), Part(transcript="Actually, goodbye.")], "Actually, goodbye."),
        ([Part(text="My fan is slow. " + meta)], "My fan is slow."),
        ([Part(transcript="My television says the agent speaking was interrupted.")], "My television says the agent speaking was interrupted."),
    ):
        c = Context(supplied[0])
        c.get_last_user_input = lambda: supplied
        reply = run(monkeypatch, c)
        record = next(v for name, v in reply if name == "record_call_turn")
        assert record["utterance"] == expected
    assert run(monkeypatch, Context(Part(text=meta))) == []
