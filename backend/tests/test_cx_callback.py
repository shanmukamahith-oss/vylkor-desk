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
        self.state.pop(name, None)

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
    assert "could not verify" in run(monkeypatch, c)[0][1]
    c.event_id = "2"
    assert run(monkeypatch, c) == expected
    # An actual MCP response is a second model invocation, not another caller utterance.
    response = SimpleNamespace(name="record_call_turn", response={"output": {"status": "active", "verifiedAccount": False}})
    assert run(monkeypatch, c, [Part(function_response=response)]) is None


def test_silent_poll_delivers_real_supervisor_text_once_and_never_closes_line(monkeypatch):
    c = Context(Part(text="I need help"))
    run(monkeypatch, c)
    response = SimpleNamespace(name="record_call_turn", response={"structuredContent": {"status": "standby", "queue": "Billing", "confirmation": "Accepted by Billing."}})
    assert run(monkeypatch, c, [Part(function_response=response)]) == [("text", "Accepted by Billing.")]
    c.event_id = "2"
    c.part = Part(text="<event>no user activity detected</event>")
    assert run(monkeypatch, c) == [("get_phone_handoff", {})]
    response = SimpleNamespace(name="get_phone_handoff", response={"content": [{"text":
        '{"status":"supervisor","queue":"Billing","confirmation":"Accepted by Billing.","supervisorMessage":"I have your invoice.","supervisorMessageId":"m1"}'}]})
    assert run(monkeypatch, c, [Part(function_response=response)]) == [("text", "I have your invoice.")]
    assert run(monkeypatch, c, [Part(function_response=response)]) == [("text", "Accepted by Billing.")]
    c.event_id = "3"
    c.part = Part(text="<event>sys.remote-call-disconnected</event>")
    assert [p[0] for p in run(monkeypatch, c)] == ["end_phone_call", "end_session"]


def test_session_start_and_unrelated_tools_never_create_fictitious_caller_lines(monkeypatch):
    c = Context(Part(text="<event>session start</event>"))
    assert run(monkeypatch, c) is None
    r = SimpleNamespace(name="get_ticket_status", response={"status": "found"})
    assert run(monkeypatch, c, [Part(function_response=r)]) is None


def test_published_callback_executes_google_display_name_and_requires_confirmation(monkeypatch):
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
    assert before(ctx, query)[0][0] == "Vylkor_Desk_tools_record_call_turn"
    assert "could not verify" in before(ctx, query)[0][1]
    failure = SimpleNamespace(name="Vylkor_Desk_tools_record_call_turn", response={"error": "timeout"})
    query.contents[-1].parts = [Part(function_response=failure)]
    assert "could not verify" in before(ctx, query)[0][1]
    success = SimpleNamespace(name="Vylkor_Desk_tools_record_call_turn", response={
        "text_output": [{"status": "escalated", "queue": "Billing", "confirmation": "Your case was assigned to Billing."}]})
    query.contents[-1].parts = [Part(function_response=success)]
    assert before(ctx, query) == [("text", "Your case was assigned to Billing.")]
    exec(compile(after[0]["pythonCode"], "<CES after-tool callback>", "exec"), sandbox)
    ctx.set_variable("vylkor_last_turn", "pending:1")
    sandbox["after_tool_callback"](SimpleNamespace(name="Vylkor_Desk_tools_record_call_turn"), {}, ctx, success.response)
    assert before(ctx, SimpleNamespace(config=None, contents=[])) == [("text", "Your case was assigned to Billing.")]
