import db as dbmod
from models import Call


def make_agent(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/a.db")
    from experiences.concierge.agent import ConciergeAgent
    return ConciergeAgent()


def test_agent_route_and_name(tmp_path):
    agent = make_agent(tmp_path)
    assert agent.get_name() == "concierge"
    assert agent.route == "/agents/concierge"


def test_agent_has_tools(tmp_path):
    agent = make_agent(tmp_path)
    swml = agent._render_swml()
    for tool in ("highlight_pillar", "recommend_demos", "save_visitor_profile"):
        assert tool in swml


def test_video_urls_use_configured_app_url(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_URL", "https://show.example.com")
    agent = make_agent(tmp_path)
    agent.on_swml_request({"call": {"call_id": "c-vid"}}, "/agents/concierge")
    swml = agent._render_swml()
    assert "https://mcdn.signalwire.com/videos/2026_sigmond_idle_1080.mp4" in swml
    assert "https://mcdn.signalwire.com/videos/2026_sigmond_talking_1080.mp4" in swml


def test_languages_and_hints_do_not_grow_per_request(tmp_path):
    agent = make_agent(tmp_path)
    agent.on_swml_request({"call": {"call_id": "c-1"}}, "/agents/concierge")
    hints_after_first = len(agent._hints)
    agent.on_swml_request({"call": {"call_id": "c-2"}}, "/agents/concierge")
    assert len(agent._languages) == 1
    assert len(agent._hints) == hints_after_first


def test_record_call_start_with_session_id(tmp_path):
    agent = make_agent(tmp_path)
    agent.record_call_start({
        "call": {"call_id": "c-77",
                 "user_variables": {"showcase_session_id": "sess-5"}}})
    s = dbmod.SessionLocal()
    try:
        call = s.query(Call).filter_by(call_id="c-77").one()
        assert call.session_id == "sess-5" and call.experience == "concierge"
    finally:
        s.close()


def test_record_call_start_vars_user_variables_shape(tmp_path):
    """The live Call Fabric SWML request carries variables at
    vars.userVariables (camelCase), NOT call.user_variables.
    Shape taken from a real browser call."""
    agent = make_agent(tmp_path)
    agent.record_call_start({
        "call": {"call_id": "c-live", "direction": "inbound"},
        "vars": {"userVariables": {"showcase_session_id": "sess-5",
                                   "experience": "concierge"}}})
    s = dbmod.SessionLocal()
    try:
        assert s.query(Call).filter_by(call_id="c-live").one().session_id == "sess-5"
    finally:
        s.close()


def test_answer_verb_max_duration_capped(tmp_path):
    """No demo call may run past the server-enforced 5-minute cap."""
    agent = make_agent(tmp_path)
    swml = agent._render_swml()
    assert "max_duration" in swml and "300" in swml


def test_record_call_start_without_session_id(tmp_path):
    agent = make_agent(tmp_path)
    agent.record_call_start({"call": {"call_id": "c-88"}})
    s = dbmod.SessionLocal()
    try:
        assert s.query(Call).filter_by(call_id="c-88").one().session_id is None
    finally:
        s.close()


def test_record_call_start_idempotent(tmp_path):
    agent = make_agent(tmp_path)
    payload = {"call": {"call_id": "c-99"}}
    agent.record_call_start(payload)
    agent.record_call_start(payload)
    s = dbmod.SessionLocal()
    try:
        assert s.query(Call).filter_by(call_id="c-99").count() == 1
    finally:
        s.close()


def test_startup_provisions_nothing(tmp_path, monkeypatch):
    """M8: token minting moved to the visitor's own connected space via
    swx.provision.ensure_handler, and the app's own-space startup
    provisioning loop was retired (swx/fabric.py::setup_handler is now
    deleted outright rather than left dormant).

    Nothing may provision, or publish an address, during
    create_server()/app startup: the first network call to SignalWire must
    wait until a visitor actually asks for a call."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/s.db")
    # create_server() builds every live agent, including VoltElectricAgent,
    # which seeds a real SQLite file on first boot unless redirected.
    monkeypatch.setenv("UTILITY_DB_PATH", f"{tmp_path}/volt_electric.db")
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", f"{tmp_path}/volt_state.db")
    # Cabby and HouseCall seed SQLite files on boot as well.
    monkeypatch.setenv("CABBY_DB_PATH", f"{tmp_path}/cabby.db")
    monkeypatch.setenv("HOUSECALL_DB_PATH", f"{tmp_path}/housecall.db")
    monkeypatch.setenv("PENNY_DB_PATH", f"{tmp_path}/penny.db")

    from swx import provision
    calls = []
    monkeypatch.setattr(
        provision, "ensure_handler",
        lambda creds, key, settings, query=None: calls.append(key))
    provision.handler_registry.clear()

    from fastapi.testclient import TestClient
    from app import create_server
    server = create_server()
    with TestClient(server.app):
        pass
    assert calls == []
    assert provision.handler_registry == {}


def test_every_live_agent_sets_a_post_prompt(tmp_path, monkeypatch):
    """Without a post prompt SignalWire never sends the post-call webhook, so
    the call row keeps ended_at NULL and the captured panel stays empty.

    Exception: sidecar has no `ai` verb (it renders `ai_sidecar`), so it never
    fires the post-prompt webhook. It closes calls out through its own event
    sink instead, declared via the registry's `post_call` key."""
    # Building every agent seeds the SQLite-backed ones; keep those files
    # out of the repo root.
    for var, name in (("UTILITY_DB_PATH", "volt_electric.db"),
                      ("UTILITY_STATE_DB_PATH", "volt_state.db"),
                      ("CABBY_DB_PATH", "cabby.db"),
                      ("HOUSECALL_DB_PATH", "housecall.db"),
                      ("PENNY_DB_PATH", "penny.db")):
        monkeypatch.setenv(var, f"{tmp_path}/{name}")
    from experiences.registry import EXPERIENCES
    for entry in EXPERIENCES:
        if not entry["live"]:
            continue
        if entry.get("post_call"):
            continue
        agent = entry["agent_factory"]()
        assert agent.get_post_prompt(), f"{entry['key']} has no post prompt"


def test_sidecar_declares_post_call_instead_of_post_prompt():
    from experiences.registry import get
    entry = get("sidecar")
    assert entry["post_call"] == "sidecar_events"
