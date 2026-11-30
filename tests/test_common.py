import db as dbmod
from models import Call


class FakeAgent:
    """Minimal stand-in exposing what the mixin needs from AgentBase."""
    def __init__(self, name="fake"):
        self._name = name
        self.answer_config = None
    def get_name(self):
        return self._name
    def add_answer_verb(self, config):
        self.answer_config = config
    def get_full_url(self, include_auth=False):
        return "http://fallback.example"


def make_mixed(tmp_path, monkeypatch, name="fake", app_url=""):
    from experiences.common import ShowcaseAgentMixin
    monkeypatch.setenv("APP_URL", app_url) if app_url else \
        monkeypatch.delenv("APP_URL", raising=False)
    monkeypatch.delenv("SWML_PROXY_URL_BASE", raising=False)
    # Settings.app_url also derives from the Replit environment, which is
    # populated when the suite runs inside a repl. Clearing these keeps
    # "no app_url configured" actually meaning that.
    monkeypatch.delenv("REPLIT_DOMAINS", raising=False)
    monkeypatch.delenv("REPLIT_DEV_DOMAIN", raising=False)
    dbmod.init_db(f"sqlite:///{tmp_path}/c.db")

    class Mixed(ShowcaseAgentMixin, FakeAgent):
        pass
    agent = Mixed(name=name)
    agent.showcase_setup()
    return agent


def test_setup_applies_max_duration(tmp_path, monkeypatch):
    agent = make_mixed(tmp_path, monkeypatch)
    assert agent.answer_config == {"max_duration": 300}


def test_media_url_prefers_app_url(tmp_path, monkeypatch):
    agent = make_mixed(tmp_path, monkeypatch, app_url="https://show.example.com")
    assert agent.media_url("x.mp4") == "https://show.example.com/static/x.mp4"


def test_media_url_falls_back(tmp_path, monkeypatch):
    agent = make_mixed(tmp_path, monkeypatch)
    assert agent.media_url("x.mp4") == "http://fallback.example/static/x.mp4"


def test_extract_vars_camelcase_first(tmp_path, monkeypatch):
    agent = make_mixed(tmp_path, monkeypatch)
    assert agent.extract_user_vars(
        {"vars": {"userVariables": {"showcase_session_id": "sess-7"}}}
    ) == {"showcase_session_id": "sess-7"}
    assert agent.extract_user_vars(
        {"call": {"user_variables": {"showcase_session_id": "sess-8"}}}
    ) == {"showcase_session_id": "sess-8"}
    assert agent.extract_user_vars({}) == {}


def test_record_call_start_uses_agent_name(tmp_path, monkeypatch):
    agent = make_mixed(tmp_path, monkeypatch, name="guacamole")
    agent.record_call_start({
        "call": {"call_id": "c-mix"},
        "vars": {"userVariables": {"showcase_session_id": "sess-3"}}})
    s = dbmod.SessionLocal()
    try:
        row = s.query(Call).filter_by(call_id="c-mix").one()
        assert row.experience == "guacamole" and row.session_id == "sess-3"
    finally:
        s.close()


def test_record_call_start_idempotent_and_safe(tmp_path, monkeypatch):
    agent = make_mixed(tmp_path, monkeypatch)
    payload = {"call": {"call_id": "c-2x"},
               "vars": {"userVariables": {"showcase_session_id": "sess-999999"}}}
    agent.record_call_start(payload)
    agent.record_call_start(payload)
    s = dbmod.SessionLocal()
    try:
        rows = s.query(Call).filter_by(call_id="c-2x").all()
        assert len(rows) == 1 and rows[0].session_id == "sess-999999"
    finally:
        s.close()


def test_record_call_start_without_session_id(tmp_path, monkeypatch):
    agent = make_mixed(tmp_path, monkeypatch)
    agent.record_call_start({"call": {"call_id": "c-nosess"}})
    s = dbmod.SessionLocal()
    try:
        row = s.query(Call).filter_by(call_id="c-nosess").one()
        assert row.session_id is None
    finally:
        s.close()


def _event_from(result):
    """Pull the tool_activity payload back out of a result's SWML action."""
    for action in result.to_dict().get("action", []):
        if not isinstance(action, dict) or "SWML" not in action:
            continue
        for verb in action["SWML"]["sections"]["main"]:
            event = verb.get("user_event", {}).get("event", {})
            if event.get("type") == "tool_activity":
                return event
    return None


def test_tool_activity_captures_say_actions():
    """A `say` action is what the caller actually hears, and several tools use
    one instead of the spoken response (guacamole's complete_order says its
    goodbye as an action so a hangup cannot cut it off). The console only ever
    received `response`, so that speech was invisible."""
    from experiences.common import ShowcaseAgentMixin
    from signalwire.core.function_result import SwaigFunctionResult

    result = SwaigFunctionResult("Order complete. The goodbye is playing.")
    result.say("Thank you! Order number four one seven is complete.")

    ShowcaseAgentMixin._emit_tool_activity(result, "complete_order", {}, {})
    event = _event_from(result)

    assert event is not None
    assert event["say"] == ["Thank you! Order number four one seven is complete."]
    assert event["result"] == "Order complete. The goodbye is playing."


def test_tool_activity_say_is_empty_when_there_is_none():
    from experiences.common import ShowcaseAgentMixin
    from signalwire.core.function_result import SwaigFunctionResult

    result = SwaigFunctionResult("Just a spoken response.")
    ShowcaseAgentMixin._emit_tool_activity(result, "review_order", {}, {})
    assert _event_from(result)["say"] == []


def test_tool_activity_collects_multiple_says_in_order():
    from experiences.common import ShowcaseAgentMixin
    from signalwire.core.function_result import SwaigFunctionResult

    result = SwaigFunctionResult("r")
    result.say("first")
    result.say("second")
    ShowcaseAgentMixin._emit_tool_activity(result, "t", {}, {})
    assert _event_from(result)["say"] == ["first", "second"]


def test_tool_activity_ignores_the_events_own_swml_action():
    """The emitter appends its own SWML user_event to the same action list.
    Reading actions after that point would be reading its own tail."""
    from experiences.common import ShowcaseAgentMixin
    from signalwire.core.function_result import SwaigFunctionResult

    result = SwaigFunctionResult("r")
    result.say("only this")
    ShowcaseAgentMixin._emit_tool_activity(result, "t", {}, {})
    ShowcaseAgentMixin._emit_tool_activity(result, "t", {}, {})
    # Second emit must still see exactly one say, not a growing list.
    events = [a for a in result.to_dict().get("action", []) if "SWML" in a]
    assert len(events) == 2
    assert _event_from(result)["say"] == ["only this"]
