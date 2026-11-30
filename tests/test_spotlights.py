"""Spotlight entries: live=False + spotlight=True registry rows that render
in-app scripted tours (rail button + template + partial) but never build an
agent."""
from experiences.registry import get

SPOTLIGHT_KEYS = {"veronica", "assistant"}


def test_spotlight_entries_shaped():
    for key in SPOTLIGHT_KEYS:
        e = get(key)
        assert e is not None, key
        assert e["live"] is False and e["spotlight"] is True
        assert e["agent_factory"] is None
        assert e["template"] == f"{key}.html"
        assert e["route"] == f"/experiences/{key}"
        assert e["external_url"].startswith("https://github.com/signalwire-demos/")
        assert e["tools"], key
        for t in e["tools"]:
            assert t["name"] and t["description"], (key, t)


def test_spotlight_page_renders_not_redirects(client):
    for key in SPOTLIGHT_KEYS:
        resp = client.get(f"/experiences/{key}", follow_redirects=False)
        assert resp.status_code == 200, key


def test_spotlight_partial_renders(client):
    for key in SPOTLIGHT_KEYS:
        resp = client.get(f"/experiences/{key}/partial")
        assert resp.status_code == 200, key
        assert f'data-demo="{key}"' in resp.text


def test_overview_renders_spotlights_as_buttons(client):
    # The left rail is gone (2026-07-27); spotlights render as data-goto
    # buttons on the overview's index instead of rail data-key buttons.
    html = client.get("/experiences").text
    for key in SPOTLIGHT_KEYS:
        assert f'data-goto="{key}"' in html, key
        assert f'href="https://github.com/signalwire-demos/{key}' not in html, key
    assert ">TOUR<" in html


def test_spotlights_never_build_agents():
    """app.py's registration loop must skip spotlight entries (no agent_factory)."""
    for key in SPOTLIGHT_KEYS:
        assert get(key)["agent_factory"] is None


def test_veronica_partial_has_replay_and_tools(client):
    html = client.get("/experiences/veronica/partial").text
    assert "data-replay-feed" in html
    assert "confirm_identity" in html          # console catalog renders real tools
    assert "swml_change_step" in html          # real routing source in view-code
    assert "TOUR" in html


def test_assistant_partial_has_persona_toggle(client):
    html = client.get("/experiences/assistant/partial").text
    assert "data-replay-feed" in html
    assert 'data-persona="customer"' in html and 'data-persona="owner"' in html
    assert "book_appointment" in html
    assert "is_owner_calling" in html   # the real ANI-match pivot code is on the page
    assert "get_appointment_types" in html  # tool catalog renders every fired tool


def test_spotlight_pages_never_offer_provisioning(client):
    for key in SPOTLIGHT_KEYS:
        html = client.get(f"/experiences/{key}/partial").text
        assert "cta-provision" not in html, key
    # live demos keep the provisioning card (guacamole, ginos, bobbys, and
    # afterhours are all hosted-UI now and their /partial routes redirect to
    # /apps/<key>/ instead of rendering the CTA partial; the concierge used to
    # stand in here and is hidden now, so assistant_live does).
    assert "cta-provision" in client.get("/experiences/assistant_live/partial").text
