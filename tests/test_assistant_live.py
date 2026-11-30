"""The shared assistant_live agent: a real, callable backend for the
click-to-call button on both the Personal Assistant and Veronica scripted-
tour pages (Task 10). Registered live/callable in its own right, unlike
those two spotlight entries."""
from experiences.registry import get


def _connect(client, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})


def _patch_provision(monkeypatch, address="/x", address_id="a-1"):
    from swx import provision
    monkeypatch.setattr(provision, "ensure_handler",
                        lambda creds, key, settings: {
                            "resource_id": "h", "address_id": address_id, "address": address})
    monkeypatch.setattr(provision, "mint_guest_token", lambda creds, addr_id: "tok")


def test_registry_has_assistant_live():
    entry = get("assistant_live")
    assert entry is not None
    assert entry["live"] is True
    assert not entry.get("hidden")
    assert entry["route"] == "/agents/assistant_live"
    assert entry["agent_factory"] is not None
    agent = entry["agent_factory"]()
    assert agent.get_name() == "assistant_live"


def test_assistant_live_agent_imports_and_has_tools():
    from experiences.assistant_live.agent import AssistantLiveAgent
    agent = AssistantLiveAgent()
    swml = agent._render_swml()
    for tool in ("check_availability", "book_appointment", "take_message",
                 "schedule_callback"):
        assert tool in swml


def test_assistant_live_tool_emits_user_event():
    from experiences.assistant_live.agent import AssistantLiveAgent
    agent = AssistantLiveAgent()
    day = next(iter(agent.availability))
    result = agent._tool_registry.get_all_functions()["check_availability"].handler(
        {"day": day}, {"global_data": {}})
    actions = result.to_dict().get("action") or []
    found = []
    for a in actions:
        section = ((a.get("SWML") or {}).get("sections") or {}).get("main") or []
        found.extend(section)
    assert any(isinstance(s, dict) and "user_event" in s for s in found), actions


def test_token_assistant_live_mints(client, monkeypatch):
    _connect(client, monkeypatch)
    _patch_provision(monkeypatch)
    r = client.get("/api/token/assistant_live")
    assert r.status_code == 200
    data = r.json()
    assert data["token"] == "tok" and data["address"] == "/x"


def test_assistant_partial_has_real_call_stage_and_replay_fallback(client):
    html = client.get("/experiences/assistant/partial").text
    assert 'id="assistant-live-call"' in html
    assert 'id="connect-btn"' in html
    assert "Call the assistant" in html
    # The scripted tour must still be present, just relabeled as a fallback.
    assert 'id="assistant-replay"' in html
    assert "data-replay-feed" in html
    assert "Watch a replay" in html


def test_veronica_partial_has_real_call_stage_and_replay_fallback(client):
    html = client.get("/experiences/veronica/partial").text
    assert 'id="veronica-live-call"' in html
    assert 'id="connect-btn"' in html
    assert "Call the assistant" in html
    assert 'id="veronica-replay"' in html
    assert "data-replay-feed" in html
    assert "Watch a replay" in html


def test_assistant_live_own_partial_renders(client):
    r = client.get("/experiences/assistant_live/partial")
    assert r.status_code == 200
    assert 'data-demo="assistant_live"' in r.text
