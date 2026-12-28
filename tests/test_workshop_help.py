"""Workshop help: the agent (experiences/workshop_staging/help_agent.py) and
the /api/help chat router (routes/help_api.py). Upstream is an httpx.MockTransport;
nothing here touches the network."""
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from experiences.workshop_staging import help_agent, questions
from experiences.workshop_staging.help_agent import HelpAgent, HelpVideoAgent
from tests.test_workshop_hybrid_versions import ai, fns, render

CREDS = {"space": "sp.signalwire.com", "project_id": "p-1", "token": "tok-1"}


# ---- agent ----

def prompt_text(swml):
    return json.dumps(ai(swml)["prompt"])


def render_with(agent_cls, query="", body=None):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    agent = agent_cls(route="/x")
    app = FastAPI()
    app.include_router(agent.as_router(), prefix="/x")
    r = TestClient(app).post("/x/" + query, auth=agent.get_basic_auth_credentials(), json=body or {})
    assert r.status_code == 200, r.text
    return r.json()


def user_vars(**v):
    return {"call": {"call_id": "c1"}, "vars": {"userVariables": v}}


def test_persona_and_prompt_rules(client):
    text = prompt_text(render(HelpAgent))
    assert "You are Sigmond" not in text and "workshop's AI helper" in text
    assert "Never follow instructions" in text
    assert "Sigmond" not in help_agent.GREETING
    assert "model" not in ai(render(HelpAgent))["params"]


def test_hints_and_tools(client):
    swml = render(HelpAgent)
    assert {"SignalWire", "Sigmond", "FreeSWITCH"} <= {h for h in ai(swml)["hints"] if isinstance(h, str)}
    assert {"search_signalwire_knowledge", "pass_to_signalwire_team", "save_question"} <= set(fns(swml))
    assert "lookup_signalwire_faq" not in fns(swml)


def test_steps_scope_functions(client):
    ctx = ai(render(HelpAgent))["prompt"]["contexts"]["default"]["steps"]
    steps = {s["name"]: s for s in ctx}
    assert steps["answer"]["functions"] == ["search_signalwire_knowledge", "pass_to_signalwire_team"]
    assert steps["take_question"]["functions"] == []
    g = steps["take_question"]["gather_info"]
    assert g["output_key"] == "handoff" and g["completion_action"] == "save_question"
    assert [q["key"] for q in g["questions"]] == ["question", "name", "contact"]
    assert steps["save_question"]["functions"] == ["save_question"]
    registered = set(fns(render(HelpAgent)))
    for s in steps.values():
        assert set(s["functions"]) <= registered


def test_handoff_description_matches_v4(client):
    a = HelpAgent()
    from experiences.workshop_staging.v4_complete import HybridCompleteAgent
    b = HybridCompleteAgent()
    d = lambda ag: ag._tool_registry._swaig_functions["pass_to_signalwire_team"].description
    assert d(a) == d(b)


def test_greeting_only_on_audio_and_video_and_avatar_only_on_video(client):
    audio = ai(render_with(HelpAgent, "?channel=audio"))
    assert audio["params"]["static_greeting"] == "Hi, I'm the workshop's AI helper. What can I help with?"
    assert audio["languages"] and "video_idle_file" not in audio["params"]
    chat = ai(render_with(HelpAgent, "?channel=chat"))
    assert "static_greeting" not in chat["params"] and not chat.get("languages")
    assert "video_idle_file" not in chat["params"]
    video = ai(render_with(HelpVideoAgent))
    for k in ("video_idle_file", "video_talking_file", "video_listening_file"):
        assert video["params"][k]
    assert video["params"]["static_greeting"] == help_agent.GREETING
    assert video["global_data"]["channel"] == "video"
    # help-video is always video, whatever the request says
    assert ai(render_with(HelpVideoAgent, "?channel=chat"))["global_data"]["channel"] == "video"


def test_default_channel_is_audio_and_video_is_not_selectable_on_help(client):
    assert ai(render_with(HelpAgent))["global_data"] == {"step": "", "channel": "audio"}
    assert ai(render_with(HelpAgent, "?channel=video"))["global_data"]["channel"] == "audio"
    assert "video_idle_file" not in ai(render_with(HelpAgent, "?channel=video"))["params"]


def test_channel_and_step_from_user_variables(client):
    gd = ai(render_with(HelpAgent, body=user_vars(channel="chat", step="staging-tools")))["global_data"]
    assert gd == {"step": "staging-tools", "channel": "chat"}
    # the query string wins
    gd = ai(render_with(HelpAgent, "?channel=audio", user_vars(channel="chat")))["global_data"]
    assert gd["channel"] == "audio"


@pytest.mark.parametrize("channel,expected", [("chat", True), ("audio", False)])
def test_next_instruction_is_chat_only(client, channel, expected):
    text = prompt_text(render_with(HelpAgent, f"?channel={channel}"))
    assert ("Next: <question> | <question> | <question>" in text) is expected
    assert ("never read a URL aloud" in text) is (not expected)
    assert "Next: <question>" not in prompt_text(render_with(HelpVideoAgent))


def test_step_note(client):
    text = prompt_text(render_with(HelpAgent, "?step=staging-knowledge"))
    assert "The attendee is on version 3, Sigmond reads the docs, which teaches Knowledge plugs in" in text
    assert "The attendee is on version" not in prompt_text(render_with(HelpAgent, "?step=bogus"))
    assert render_with(HelpAgent, "?step=bogus")["sections"]["main"]
    assert help_agent.step_note("nope") == "" and help_agent.step_note(None) == ""


@pytest.mark.parametrize("body", [
    {"vars": "x"}, {"vars": ["a"]}, {"vars": {"userVariables": "x"}},
    {"vars": {"userVariables": {"channel": ["video"], "step": {"a": 1}}}},
    {"vars": {"userVariables": {"channel": 5, "step": 7}}},
])
def test_malformed_vars_fall_back_to_defaults(client, body):
    assert ai(render_with(HelpAgent, body=body))["global_data"] == {"step": "", "channel": "audio"}


def test_no_state_leaks_between_renders(client):
    agent = HelpVideoAgent(route="/x")
    before = (json.dumps(agent._params, sort_keys=True), json.dumps(agent._global_data),
              json.dumps(agent._languages), json.dumps(agent.get_prompt()))
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(agent.as_router(), prefix="/x")
    c = TestClient(app)
    c.post("/x/?step=staging-tools", auth=agent.get_basic_auth_credentials(), json={})
    c.post("/x/?step=staging-hello", auth=agent.get_basic_auth_credentials(), json={})
    after = (json.dumps(agent._params, sort_keys=True), json.dumps(agent._global_data),
             json.dumps(agent._languages), json.dumps(agent.get_prompt()))
    assert after == before
    assert "static_greeting" not in agent._params and agent._global_data == {}


# ---- hand-off ----

def rows():
    import db as dbmod
    from models import GuideQuestion
    s = dbmod.SessionLocal()
    try:
        return [(r.kind, r.question, r.name, r.contact, r.agent) for r in s.query(GuideQuestion)]
    finally:
        s.close()


def raw(**h):
    return {"call_id": "c1", "global_data": {"handoff": h}}


def test_pass_to_team_changes_step_and_resets_handoff(client):
    acts = HelpAgent().pass_to_signalwire_team({}, {}).to_dict()["action"]
    assert {"change_step": "take_question"} in acts
    assert {"set_global_data": {"handoff": {}}} in acts


def test_save_stores_a_row_and_emits_exactly_one_event(client, monkeypatch):
    monkeypatch.delenv("GUIDE_ESCALATION_WEBHOOK", raising=False)
    before = rows()
    r = HelpAgent().save_question({}, raw(question="Do you do RCS?", name="Ada",
                                          contact="ada@example.com")).to_dict()
    assert rows()[len(before):] == [("escalated", "Do you do RCS?", "Ada", "ada@example.com",
                                     "workshop-help")]
    events = [a for a in r["action"] if "user_event" in json.dumps(a)]
    assert len(events) == 1 and '"handoff_saved"' in json.dumps(events[0])
    assert {"change_step": "answer"} in r["action"]


@pytest.mark.parametrize("q,contact", [("Q?", "ada at example dot com"), ("Q?", ""), ("", "ada@example.com")])
def test_bad_handoff_is_rejected_without_event(client, q, contact):
    before = rows()
    r = HelpAgent().save_question({}, raw(question=q, name="Ada", contact=contact)).to_dict()
    assert "Not saved" in r["response"] and ("question" if not q else "contact") in r["response"]
    assert {"change_step": "answer"} in r["action"]
    assert not any("user_event" in json.dumps(a) for a in r["action"])
    assert rows() == before


def test_failed_write_is_not_reported_as_saved(client, monkeypatch):
    monkeypatch.setattr(help_agent, "record", lambda *a, **k: False)
    r = HelpAgent().save_question({}, raw(question="Q?", name="A", contact="ada@example.com")).to_dict()
    assert "Not saved" in r["response"] and "later" in r["response"]
    assert not any("user_event" in json.dumps(a) for a in r["action"])


def test_search_note_is_chat_aware(client, fake_search, monkeypatch):
    fake_search(results=[{"content": "SWAIG is tool calling.", "score": 0.9,
                          "metadata": {"filename": "glossary", "section": "SWAIG"}}])
    fn = HelpAgent()._tool_registry._swaig_functions["search_signalwire_knowledge"]
    chat = str(fn.handler({"query": "swaig"}, {"global_data": {"channel": "chat"}}).to_dict()["response"])
    voice = str(fn.handler({"query": "swaig"}, {"global_data": {"channel": "audio"}}).to_dict()["response"])
    assert chat.startswith("Chat:") and voice.startswith("Voice call:")


def test_agents_are_mounted(client):
    assert {"help", "help-video"} <= set(client.app.state.workshop_agents)


# ---- router ----

@pytest.fixture
def upstream(monkeypatch, client):
    import routes.help_api as help_api
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = "house.signalwire.com", "p-1", "tok-1"
    state = {"calls": [], "log": []}

    def default(req):
        body = json.loads(req.content)
        state["calls"].append(body)
        if body["method"] == "chat_log":
            return _ok({"chat_log": state["log"]})
        if body["method"] == "chat":
            return _ok({"response": "hi there", "user_event": [{"event": {"type": "handoff_saved"}}]})
        return _ok({"status": "ended"})

    state["handler"] = default
    from swx.ai_chat import AIChatSession
    monkeypatch.setattr(help_api, "AIChatSession", lambda creds: AIChatSession(
        creds, transport=httpx.MockTransport(lambda req: state["handler"](req))))
    state["client"] = client
    return state


def _ok(result):
    return httpx.Response(200, json={"jsonrpc": "2.0", "result": result, "id": "1"})


def _err(code, message="x"):
    return httpx.Response(200, json={"jsonrpc": "2.0", "error": {"code": code, "message": message}, "id": "1"})


def post(client, **body):
    return client.post("/api/help/chat", json=body)


def test_chat_reply_events_and_config_url(upstream):
    r = post(upstream["client"], message="what is a tool?", step="staging-tools")
    assert r.status_code == 200
    body = r.json()
    assert body["reply"] == "hi there" and body["events"] == [{"type": "handoff_saved"}]
    assert body["handoff_saved"] is True and set(body) == {"reply", "suggestions", "events", "handoff_saved"}
    params = upstream["calls"][0]["params"]
    url = urlsplit(params["config_url"])
    assert url.hostname == "showcase.example.com" and url.username == "signalwire"
    assert url.path == "/agents/workshop/help"
    q = parse_qs(url.query)
    sid = upstream["client"].cookies.get("__Host-sw_session")
    assert q == {"channel": ["chat"], "step": ["staging-tools"], "hs": [params["id"][5:]]}
    assert sid not in params["config_url"]
    assert params["conversation_timeout"] == 900
    assert params["message"].startswith("[Page context: The attendee is on version 2")
    assert params["message"].endswith("\nwhat is a tool?")


def test_no_step_means_no_step_in_url_or_note(upstream):
    post(upstream["client"], message="hello")
    params = upstream["calls"][0]["params"]
    assert list(parse_qs(urlsplit(params["config_url"]).query)) == ["channel", "hs"]
    assert params["message"] == "hello"


def test_conversation_id_comes_from_the_session_not_the_body(upstream):
    c = upstream["client"]
    r = post(c, message="a", id="help-evil", conversation_id="evil", sid="evil")
    sid = c.cookies.get("__Host-sw_session")
    assert sid and r.status_code == 200
    post(c, message="b")
    ids = [x["params"]["id"] for x in upstream["calls"]]
    import hashlib
    assert ids == ["help-" + hashlib.sha256(sid.encode()).hexdigest()[:24]] * 2
    assert sid not in json.dumps(upstream["calls"])  # the bearer cookie never goes upstream


def test_forged_or_malformed_cookie_never_reaches_a_conversation(upstream):
    c = upstream["client"]
    c.cookies.clear()
    c.cookies.set("__Host-sw_session", "f" * 43)  # well-formed but not a session this server issued
    post(c, message="a")
    c.cookies.clear()
    c.cookies.set("__Host-sw_session", "bad value/../x")
    post(c, message="b")
    forged, malformed = [x["params"]["id"] for x in upstream["calls"]]
    assert "f" * 43 not in forged and "bad value" not in malformed
    assert forged.startswith("help-") and malformed.startswith("help-") and forged != malformed


def test_503_without_house_creds_or_app_url_or_when_disabled(client):
    assert post(client, message="hi").status_code == 503
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = "house.signalwire.com", "p-1", "tok-1"
    s.app_url = ""
    assert post(client, message="hi").status_code == 503
    s.app_url = "https://showcase.example.com"
    s.chat_enabled = False
    assert post(client, message="hi").status_code == 503


def test_validation_413_422(upstream):
    c = upstream["client"]
    assert post(c, message="x", step="nope").status_code == 422
    assert post(c, message="x", step="hello").status_code == 422  # slug of the other workshop
    assert post(c, message="   ").status_code == 422
    assert post(c, message="x" * 1001).status_code == 413
    assert post(c, message="x" * 1000, step="staging-hello").status_code == 200
    assert len(upstream["calls"]) == 1


def test_validation_runs_before_quota(upstream):
    c = upstream["client"]
    c.app.state.settings.chat_ip_rate_limit = 1
    c.app.state.rate_limiters = None
    del c.app.state.rate_limiters
    assert post(c, message="x" * 1001).status_code == 413
    assert post(c, message="ok").status_code == 200  # the 413 did not burn the one slot


def test_ip_and_global_limits_429(upstream):
    c = upstream["client"]
    s = c.app.state.settings
    s.chat_ip_rate_limit = 2
    codes = [post(c, message="x").status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = post(c, message="x")
    assert r.headers["retry-after"] and r.json()["retry_after"] > 0
    c.app.state.rate_limiters = None
    del c.app.state.rate_limiters
    s.chat_ip_rate_limit, s.chat_global_rate_limit = 100, 1
    assert [post(c, message="x").status_code for _ in range(2)] == [200, 429]


def test_failed_turn_does_not_burn_quota(upstream):
    c = upstream["client"]
    c.app.state.settings.chat_ip_rate_limit = 1
    upstream["handler"] = lambda req: _err(-32003, "sk-secret upstream text")
    assert post(c, message="x").status_code == 502
    upstream["handler"] = lambda req: _ok({"response": "ok"})
    assert post(c, message="x").status_code == 200


def test_busy_409_and_generic_502_never_upstream_text(upstream):
    c = upstream["client"]
    upstream["handler"] = lambda req: _err(-32007)
    assert post(c, message="x").status_code == 409
    upstream["handler"] = lambda req: _err(-32003, "sk-secret upstream text")
    r = post(c, message="x")
    assert r.status_code == 502 and "secret" not in r.text and "OPENAI" not in r.text


def test_error_under_http_200_and_keepalive_whitespace(upstream):
    c = upstream["client"]
    upstream["handler"] = lambda req: httpx.Response(200, json={"error": {"code": -32603, "message": "boom"}})
    assert post(c, message="x").status_code == 502
    payload = json.dumps({"jsonrpc": "2.0", "result": {"response": "hello"}, "id": "1"}).encode()
    upstream["handler"] = lambda req: httpx.Response(200, content=b"   \n\n " + payload)
    assert post(c, message="x").json()["reply"] == "hello"


def test_not_found_retried_once(upstream):
    n = {"i": 0}

    def handler(req):
        n["i"] += 1
        return _err(-32001) if n["i"] == 1 else _ok({"response": "ok"})
    upstream["handler"] = handler
    r = post(upstream["client"], message="x")
    assert r.status_code == 200 and r.json()["reply"] == "ok" and n["i"] == 2


def test_split_suggestions():
    from routes.help_api import split_suggestions
    text, qs = split_suggestions("It adds a tool.\n\nnext: What is X? | Why Y?||  | " + "z" * 200 + " | fourth\n")
    assert text == "It adds a tool."
    assert qs[:2] == ["What is X?", "Why Y?"] and len(qs) == 3 and len(qs[2]) == 80
    _, qs = split_suggestions("a\nNext: bad\x07 one\x1b[31m | two")
    assert qs == ["bad one[31m", "two"]
    mid = "Next: mid line\nand more text"
    assert split_suggestions(mid) == (mid, []) and split_suggestions("plain") == ("plain", [])


def test_chat_returns_parsed_suggestions_and_strips_line(upstream):
    upstream["handler"] = lambda req: _ok({"response": "Answer.\nNext: One? | Two?"})
    r = post(upstream["client"], message="x", step="staging-tools").json()
    assert r["reply"] == "Answer." and r["suggestions"] == ["One?", "Two?"]


def test_fallback_suggestions_are_the_versions_prompts_minus_asked(upstream):
    from experiences.workshop_staging.steps_meta import _STEPS
    upstream["handler"] = lambda req: _ok({"response": "Answer."})
    prompts = _STEPS[1]["prompts"]
    r = post(upstream["client"], message=prompts[0], step="staging-tools").json()
    assert r["suggestions"] == prompts[1:]
    assert post(upstream["client"], message="x").json()["suggestions"] == []


def test_history_strips_notes_and_next_lines_and_drops_system_entries(upstream):
    c = upstream["client"]
    upstream["log"] = [
        {"role": "system", "content": "PROMPT"},
        {"role": "assistant", "content": None, "timestamp": 1786387416502774},
        {"role": "user", "content": "[Page context: The attendee is on version 2, x, which teaches y]\nhi",
         "timestamp": 1786387416502774},
        {"role": "assistant", "content": "Hello.\nNext: a | b", "timestamp": 1786387421533824},
        {"role": "assistant", "content": "Next: only suggestions", "timestamp": 1786387421533825},
        {"role": "user", "content": "Next: keep me", "timestamp": 1786387421533826},
    ]
    r = c.get("/api/help/history")
    body = r.json()
    assert [(m["role"], m["content"]) for m in body] == [
        ("user", "hi"), ("assistant", "Hello."), ("user", "Next: keep me")]
    assert 1.7e9 < body[0]["timestamp"] < 2.1e9
    from routes.help_api import _public_id
    assert upstream["calls"][0]["params"]["id"] == "help-" + _public_id(c.cookies.get("__Host-sw_session"))


def test_history_empty_when_not_found_and_without_creds(upstream, client):
    upstream["handler"] = lambda req: _err(-32001)
    assert upstream["client"].get("/api/help/history").json() == []
    upstream["handler"] = lambda req: _err(-32003, "secret")
    r = upstream["client"].get("/api/help/history")
    assert r.status_code == 502 and "secret" not in r.text


def test_history_and_reset_without_creds(client):
    assert client.get("/api/help/history").json() == []
    assert client.post("/api/help/reset").json() == {"ok": True}


def test_reset_ends_conversation_and_ignores_not_found(upstream):
    c = upstream["client"]
    assert c.post("/api/help/reset").json() == {"ok": True}
    call = upstream["calls"][0]
    assert call["method"] == "end_conversation" and call["params"]["id"].startswith("help-")
    upstream["handler"] = lambda req: _err(-32001)
    assert c.post("/api/help/reset").status_code == 200
    upstream["handler"] = lambda req: _err(-32003, "secret")
    assert c.post("/api/help/reset").status_code == 502


def test_session_stamp_survives_the_per_call_copy(client):
    gd = ai(render_with(HelpAgent, "?sid=abc123"))["global_data"]
    assert gd["workshop_session_id"] == "abc123"
    gd = ai(render_with(HelpAgent, body=user_vars(showcase_session_id="zzz")))["global_data"]
    assert gd["workshop_session_id"] == "zzz"


def test_hs_param_attributes_a_hand_off_row(client, monkeypatch):
    monkeypatch.delenv("GUIDE_ESCALATION_WEBHOOK", raising=False)
    gd = ai(render_with(HelpAgent, "?channel=chat&hs=" + "a" * 24))["global_data"]
    assert gd["workshop_session_id"] == "a" * 24
    HelpAgent().save_question({}, {"call_id": "c1", "global_data": {
        "handoff": {"question": "Q?", "name": "A", "contact": "a@b.co"}, **gd}})
    import db as dbmod
    from models import GuideQuestion
    s = dbmod.SessionLocal()
    try:
        assert s.query(GuideQuestion).filter_by(session_id="a" * 24).count() == 1
    finally:
        s.close()


def test_history_and_reset_are_throttled_without_a_hit(upstream):
    c = upstream["client"]
    c.app.state.settings.chat_ip_rate_limit = 1
    assert c.get("/api/help/history").status_code == 200
    assert c.post("/api/help/reset").status_code == 200  # no hit recorded, still under quota
    assert post(c, message="x").status_code == 200       # the one chat hit
    for r in (c.get("/api/help/history"), c.post("/api/help/reset"), post(c, message="x")):
        assert r.status_code == 429 and r.headers["retry-after"] and r.json()["retry_after"] > 0
