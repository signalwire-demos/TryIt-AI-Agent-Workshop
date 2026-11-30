import db as dbmod


def make_coach(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/a.db")
    from experiences.sidecar.agent import SidecarCoachAgent
    return SidecarCoachAgent()


def make_customer(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/a.db")
    from experiences.sidecar_customer.agent import SidecarCustomerAgent
    return SidecarCustomerAgent()


def test_coach_agent_builds(tmp_path):
    agent = make_coach(tmp_path)
    assert agent.get_name() == "sidecar"
    assert agent.route == "/agents/sidecar"


def test_coach_swml_shape(tmp_path):
    agent = make_coach(tmp_path)
    swml = agent._render_swml()
    assert '"ai_sidecar"' in swml
    assert '"max_duration": 300' in swml
    assert "/webhooks/sidecar/events" in swml
    assert '"connect"' in swml
    for tool in (
        "lookup_competitor", "get_account_status", "flag_buying_signal",
        "log_objection", "schedule_followup", "escalate_to_supervisor",
    ):
        assert tool in swml


def test_coach_events_url_carries_basic_auth(tmp_path, monkeypatch):
    """REGRESSION (first live call): the events sink _check_basic_auth's every
    POST, so an events URL without credentials means every coaching event 401s
    and the panel stays empty while the call itself works perfectly -- a
    completely silent failure.

    This broke because the post-prompt password is auto-provisioned into the
    database and app_secrets.materialize() exported only the SWML pair to the
    environment, while _events_url() reads Settings.from_env().
    """
    monkeypatch.setenv("APP_URL", "https://showcase.example.com")
    monkeypatch.setenv("POSTPROMPT_AUTH_USER", "postprompt")
    monkeypatch.setenv("POSTPROMPT_AUTH_PASSWORD", "s3cret")
    agent = make_coach(tmp_path)
    url = agent._events_url()
    assert url == ("https://postprompt:s3cret@showcase.example.com"
                   "/webhooks/sidecar/events")
    # And it must reach the SWML the platform actually fetches.
    assert "postprompt:s3cret@" in agent._render_swml()


def test_created_server_pins_an_authenticated_events_url(_app):
    """The other half of the same regression, through the real boot path.

    The agent cannot derive this URL itself: the post-prompt password is
    auto-provisioned into the database and only reaches app.state.settings, so
    a fresh Settings.from_env() inside the agent sees nothing and silently emits
    an unauthenticated URL. create_server() must therefore pin it.
    """
    agent = _app.state.agents["sidecar"]
    url = agent._events_url()
    host = url.split("//", 1)[1].split("/")[0]
    assert "@" in host, f"events URL carries no basic auth: {url}"
    settings = _app.state.settings
    assert url == (f"https://{settings.postprompt_user}:{settings.postprompt_password}"
                   f"@showcase.example.com/webhooks/sidecar/events")
    assert f"{settings.postprompt_user}:{settings.postprompt_password}@" in agent._render_swml()


def test_coach_swml_connects_to_customer_fallback_address(tmp_path):
    """Before the fabric handler registry is populated (or in a unit test
    that never runs the startup hook), the connect destination still falls
    back to the deterministic showcase-{key} address."""
    agent = make_coach(tmp_path)
    swml = agent._render_swml()
    assert "/public/showcase-sidecar_customer" in swml


def test_coach_swml_resolves_customer_address_from_handler_registry(tmp_path):
    from swx import provision
    agent = make_coach(tmp_path)
    provision.handler_registry["sidecar_customer"] = {
        "id": "h1", "address_id": "a1", "address": "/public/showcase-sidecar_customer"}
    try:
        swml = agent._render_swml()
        assert "/public/showcase-sidecar_customer" in swml
    finally:
        provision.handler_registry.pop("sidecar_customer", None)


def test_coach_agent_has_no_post_prompt():
    from experiences.registry import get
    assert get("sidecar")["post_call"] == "sidecar_events"


def test_coach_record_call_start(tmp_path):
    agent = make_coach(tmp_path)
    agent.on_swml_request({"call": {"call_id": "sc-1"}}, "/agents/sidecar")
    from models import Call
    s = dbmod.SessionLocal()
    try:
        call = s.query(Call).filter_by(call_id="sc-1").one()
        assert call.experience == "sidecar"
    finally:
        s.close()


def test_customer_agent_builds(tmp_path):
    agent = make_customer(tmp_path)
    assert agent.get_name() == "sidecar_customer"
    assert agent.route == "/agents/sidecar_customer"


def test_customer_agent_has_post_prompt(tmp_path):
    agent = make_customer(tmp_path)
    assert agent.get_post_prompt()


def test_customer_swml_has_answer_cap(tmp_path):
    agent = make_customer(tmp_path)
    swml = agent._render_swml()
    assert "max_duration" in swml and "300" in swml


def test_registry_shape():
    from experiences.registry import EXPERIENCES, get
    sidecar = get("sidecar")
    assert sidecar["group"] == "AI agents at work"
    assert sidecar["channel"] == "voice"
    assert sidecar["live"] is True
    assert not sidecar.get("hidden")
    assert sidecar["thumb"]

    customer = get("sidecar_customer")
    assert customer["hidden"] is True
    assert customer["live"] is True

    keys = [e["key"] for e in EXPERIENCES]
    assert keys.index("sidecar") == keys.index("concierge") + 1


def test_hidden_customer_agent_excluded_from_rail():
    from experiences.registry import rail_groups
    flat = [e["key"] for g in rail_groups() for e in g["items"]]
    assert "sidecar" in flat
    assert "sidecar_customer" not in flat


def test_sidecar_page_never_offers_provisioning(client):
    """The sidecar SWML bridges to a resource that exists only on this
    space, so a provisioned copy would strand the visitor mid-call."""
    html = client.get("/experiences/sidecar/partial").text
    assert "cta-provision" not in html


def test_hidden_agents_not_token_dialable(client, monkeypatch):
    """Hidden agents 503 even for a visitor with a connected space (M8: the
    connected-space gate runs first via Depends, but the hidden check still
    blocks the mint once past it)."""
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})
    resp = client.get("/api/token/sidecar_customer")
    assert resp.status_code == 503


# ------------------------------------------------- get_next_move (catch-all)

def test_coach_swml_carries_the_catch_all_tool(tmp_path):
    """Requiring a tool on every tick is only safe when some tool always fits.
    Without this one the model stretches lookup_competitor and
    get_account_status onto turns they do not suit."""
    assert "get_next_move" in make_coach(tmp_path)._render_swml()


def test_get_next_move_returns_a_line_and_emits_a_context_event(tmp_path):
    payload = make_coach(tmp_path)._tool_get_next_move({"stage": "pricing"}, {}).to_dict()
    assert "seats" in payload["response"]
    action = payload["action"][0]["user_event"]
    assert action["topic"] == "sidecar.copilot.next_move"
    assert action["stage"] == "pricing"
    assert action["say"] and action["why"]


def test_get_next_move_survives_an_unknown_stage(tmp_path):
    payload = make_coach(tmp_path)._tool_get_next_move({"stage": "zzz"}, {}).to_dict()
    assert payload["action"][0]["user_event"]["stage"] == "discovery"


def test_get_next_move_survives_a_missing_stage(tmp_path):
    payload = make_coach(tmp_path)._tool_get_next_move({}, {}).to_dict()
    assert payload["action"][0]["user_event"]["stage"] == "discovery"


def test_prompt_requires_a_tool_in_front_of_every_insight():
    """The pairing rule already ran tool -> insight. This is the other
    direction: an insight with no lookup behind it puts nothing new on the
    rep's screen."""
    from experiences.sidecar.agent import SIDECAR_PROMPT
    assert "get_next_move" in SIDECAR_PROMPT
    assert "insight with no tool call first" in SIDECAR_PROMPT


def test_prompt_keeps_the_skip_ban_and_both_line_shapes():
    """Regression guard on what was already here. The tool-per-turn rule must
    not have loosened the no-silence rule or the speakable-line shapes."""
    from experiences.sidecar.agent import SIDECAR_PROMPT
    assert "Never call `sidecar_skip`" in SIDECAR_PROMPT
    assert "Say:" in SIDECAR_PROMPT and "Ask:" in SIDECAR_PROMPT


def test_customer_prompt_feeds_the_coach_lookup_hooks(tmp_path):
    """A buyer who volunteers nothing leaves the coach nothing to look up."""
    swml = make_customer(tmp_path)._render_swml()
    assert "ACME" in swml
    for hook in ("renewal", "seats", "budget"):
        assert hook in swml.lower(), f"missing hook: {hook}"


def test_secure_coach_tools_pass_token_validation_end_to_end(tmp_path):
    """REGRESSION (live call): _render_swml replaced the stock render and
    dropped the per-function __token, so every secure tool (all but
    flag_competitor) answered "the security token for this function is
    invalid or expired" and the model retried until the platform flagged the
    calls as DUPLICATE. Render with a call_id, then replay the platform's
    webhook POST using exactly the URL the SWML hands out."""
    import json
    from urllib.parse import parse_qs, urlparse
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    agent = make_coach(tmp_path)
    app = FastAPI()
    app.include_router(agent.as_router(), prefix=agent.route)
    client = TestClient(app)
    call_id = "00000000-0000-4000-8000-0000000051de"
    swaig = json.loads(agent._render_swml(call_id=call_id))["sections"]["main"][1]["ai_sidecar"]["SWAIG"]
    by_name = {f["function"]: f for f in swaig["functions"]}
    user, pw = agent.get_basic_auth_credentials()

    def call(name, args, cid=call_id):
        url = by_name[name].get("web_hook_url") or swaig["defaults"]["web_hook_url"]
        params = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        body = {"function": name, "call_id": cid, "argument": {"parsed": [args]}}
        return client.post(f"{agent.route}/swaig", params=params, json=body,
                           auth=(user, pw)).json().get("response", "")

    assert call("get_next_move", {"stage": "pricing"}).startswith("Say:")
    assert "security token" not in call("get_account_status", {})
    # The token is still bound to the call: another call_id is refused.
    assert "security token" in call("get_next_move", {"stage": "pricing"}, cid="other")
