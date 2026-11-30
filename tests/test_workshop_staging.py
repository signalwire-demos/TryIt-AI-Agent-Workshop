"""The staging workshop at /staging: four hybrid versions of Sigmond.

The agents themselves are pinned in test_workshop_hybrid_*.py. This file pins
the wiring: the mounted slugs, the page data, the routes shared with the
current workshop, and the record of questions the hand-off could not answer.
"""
import json
from pathlib import Path

from experiences.workshop_staging import STAGING_AGENTS
from experiences.workshop_staging.steps_meta import staging_steps


def test_no_version_pins_a_model(client):
    for slug, _ in STAGING_AGENTS:
        agent = client.app.state.workshop_agents[slug]
        doc = json.loads(agent._render_swml())
        ai = next(v["ai"] for v in doc["sections"]["main"] if "ai" in v)
        assert "ai_model" not in ai.get("params", {}), slug


def test_escalation_posts_to_the_webhook_when_set(monkeypatch):
    from experiences.workshop_staging import questions
    sent = []

    class Thread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setenv("GUIDE_ESCALATION_WEBHOOK", "https://hooks.example.com/x")
    monkeypatch.setattr(questions.threading, "Thread", Thread)
    monkeypatch.setattr(questions.requests, "post",
                        lambda url, json, timeout: sent.append((url, json["text"])))
    questions._notify("Do you support RCS?", "Ana")
    assert sent == [("https://hooks.example.com/x",
                     "Workshop question for the SignalWire team from Ana "
                     "(contact saved in admin): Do you support RCS?")]
    assert "@" not in sent[0][1]


# -- routes shared with the current workshop -------------------------------------

def test_staging_slugs_are_mounted_and_provisionable(client):
    from routes.workshop_setup import _normalize_route
    for slug, _ in STAGING_AGENTS:
        assert slug in client.app.state.workshop_agents
        assert _normalize_route("/" + slug) == slug
    assert [s for s, _ in STAGING_AGENTS] == [
        "staging-hello", "staging-tools", "staging-knowledge", "staging-complete",
        "staging-complete-video", "help", "help-video"]
    assert _normalize_route("/hello") == "hello"     # the current workshop is untouched


def test_callme_only_redirects_to_the_staging_finale():
    from routes.workshop_api import _OUTBOUND_AGENT_ROUTE, _callme_route
    assert _callme_route({"route": "staging-complete"}) == "/agents/workshop/staging-complete"
    assert _callme_route({"route": "guide-complete"}) == _OUTBOUND_AGENT_ROUTE
    assert _callme_route({"route": "/admin"}) == _OUTBOUND_AGENT_ROUTE
    assert _callme_route(None) == _OUTBOUND_AGENT_ROUTE


# -- the page --------------------------------------------------------------------

def test_staging_copy_is_the_hybrid_copy(client):
    r = client.get("/staging")
    assert "You'll rebuild me in four versions: tools, knowledge, then a state machine." in r.text


def test_staging_page_serves_the_hybrid_versions(client):
    r = client.get("/staging")
    assert r.status_code == 200
    assert r.headers["x-robots-tag"] == "noindex, nofollow"
    assert 'name="robots" content="noindex, nofollow"' in r.text
    for s in staging_steps():
        assert f'"{s["route"]}"' in r.text
    assert 'window.WORKSHOP_FINALE_ROUTE = "staging-complete"' in r.text
    assert [s["route"] for s in staging_steps()] == [
        "/staging-hello", "/staging-tools", "/staging-knowledge", "/staging-complete"]
    assert "Compare with the current workshop" in r.text
    assert "experiences/workshop_staging/" in r.text


def test_current_workshop_is_unchanged(client):
    r = client.get("/")
    assert r.status_code == 200
    assert 'route: "/hello"' in r.text and "staging-hello" not in r.text
    assert "WORKSHOP_FINALE_ROUTE" not in r.text.split("<body", 1)[0]
    assert "staging-banner" not in r.text
    assert 'route: "/skills"' in r.text and 'route: "/complete"' in r.text
    assert "You'll rebuild me from scratch" in r.text


def test_staging_can_be_switched_off(client, monkeypatch):
    monkeypatch.setenv("WORKSHOP_STAGING", "0")
    assert client.get("/staging").status_code == 404


def test_code_panel_shows_the_real_source_and_callouts_land():
    from pathlib import Path
    here = Path("experiences/workshop_staging")
    for step in staging_steps():
        spot = step["codeSpotlight"]
        assert spot["fullCode"] == (here / spot["lang"]).read_text(), spot["lang"]
        for c in spot["callouts"]:
            assert c["anchor"] in spot["fullCode"], (spot["lang"], c["anchor"])


def test_docs_links_point_at_pages_in_the_corpus():
    from knowledge import default_kb
    urls = {d["url"] for d in default_kb().docs}
    for step in staging_steps():
        for d in step["docs"]:
            assert any(u.startswith("https://signalwire.com/docs" + d["url"]) for u in urls), d


# -- the admin view of what the guide could not answer ---------------------------

def test_admin_lists_guide_questions(client):
    from experiences.workshop_staging.questions import record
    assert client.get("/admin/api/guide-questions").status_code == 401
    record("escalated", "Can I get a demo?", {"call_id": "c9"}, name="Lee",
           contact="+15125550100", agent="workshop-staging-complete")
    record("no_docs_match", "banana bread", {"call_id": "c9"})
    r = client.get("/admin/api/guide-questions?kind=escalated",
                   auth=("admin@sw.com", "adminpw"))
    rows = r.json()["questions"]
    assert [q["question"] for q in rows] == ["Can I get a demo?"]
    assert rows[0]["contact"] == "+15125550100"


def test_the_staging_finale_dials_the_staging_video_variant():
    """Same source-level pin as test_complete_agent_channels: the browser call
    for staging-complete reaches staging-complete-video."""
    src = Path("routes/workshop_api.py").read_text()
    assert 'slug = "staging-complete-video"' in src


def test_help_card_is_mounted_on_staging_only(client):
    staging = client.get("/staging").text
    for asset in ("help-panel.css", "help-call.css", "help-panel.js", "help-call.js", "help-boot.js"):
        assert f"/static/{asset}" in staging
    home = client.get("/").text
    assert "help-panel" not in home and "help-boot" not in home and "help-call" not in home
