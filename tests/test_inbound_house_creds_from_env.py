"""Inbound click-to-call must work anonymously, configured purely from env.

tests/test_inbound_ungated.py already covers the *policy* (inbound falls back
to house creds, outbound stays gated), but it assigns `settings.sw_host`
directly and so never exercises `Settings.from_env()`. That blind spot is
exactly how the live "no token" bug shipped: the deployment had
SIGNALWIRE_SPACE set, `from_env()` only read SIGNALWIRE_SPACE_NAME, so
house_creds came back None and every anonymous browser call 403'd —
surfacing in the UI as the bare string "no token".

These tests therefore drive the whole chain from environment variables to a
minted token, for both token endpoints.
"""
import pytest

WORKSHOP_SLUGS = ("hello", "tool", "skills", "complete")
# Every live experience that a visitor can click-to-call in the gallery.
DEMO_KEYS = ("guacamole", "ginos", "bobbys", "afterhours",
             "utility", "blackjack", "santa")


@pytest.fixture
def anon_client(tmp_path, monkeypatch):
    """A visitor with NO connected space, on an app whose house space comes
    from the legacy SIGNALWIRE_SPACE spelling."""
    monkeypatch.delenv("SIGNALWIRE_SPACE_NAME", raising=False)
    monkeypatch.setenv("SIGNALWIRE_SPACE", "house")
    monkeypatch.setenv("SIGNALWIRE_PROJECT_ID", "house-proj")
    monkeypatch.setenv("SIGNALWIRE_TOKEN", "house-tok")
    monkeypatch.setenv("APP_URL", "https://showcase.example.com")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/app.db")
    monkeypatch.setenv("UTILITY_DB_PATH", f"{tmp_path}/volt.db")
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", f"{tmp_path}/volt_state.db")

    seen = {}

    from swx import provision

    def fake_ensure_handler(creds, key, settings):
        seen[f"demo:{key}"] = creds
        return {"resource_id": "r", "address_id": "a",
                "address": f"/public/showcase-{key}"}

    def fake_ensure_workshop_handler(creds, slug, settings, session_id, **kw):
        seen[f"workshop:{slug}"] = creds
        return {"resource_id": "r", "address_id": "a",
                "address": f"/public/workshop-{slug}"}

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure_handler)
    monkeypatch.setattr(provision, "ensure_workshop_handler",
                        fake_ensure_workshop_handler)
    monkeypatch.setattr(provision, "mint_guest_token",
                        lambda creds, addr: "guest-token")

    from fastapi.testclient import TestClient
    from app import create_server
    with TestClient(create_server().app, base_url="https://testserver") as c:
        yield c, seen


HOUSE = {"space": "house.signalwire.com",
         "project_id": "house-proj", "token": "house-tok"}


@pytest.mark.parametrize("slug", WORKSHOP_SLUGS)
def test_every_sigmond_stage_mints_on_house_creds(anon_client, slug):
    client, seen = anon_client
    r = client.get(f"/api/relay/config?route={slug}")
    assert r.status_code == 200, f"workshop/{slug}: {r.status_code} {r.text}"
    assert r.json()["token"] == "guest-token"
    # relay_config mints for the IN-BROWSER call, so the finale resolves to
    # Complete Sigmond's video-channel agent. The visitor asks for a VERSION
    # ("complete"); the channel is chosen for them. What this test cares about
    # is unchanged: whichever agent is provisioned, it mints on HOUSE creds.
    resolved = "complete-video" if slug == "complete" else slug
    assert seen[f"workshop:{resolved}"] == HOUSE


def test_relay_config_defaults_to_the_final_stage(anon_client):
    """workshop.html calls /api/relay/config with no route for the landing
    orb; that path must not 403 either."""
    client, _seen = anon_client
    r = client.get("/api/relay/config")
    assert r.status_code == 200, r.text
    assert r.json()["token"] == "guest-token"


@pytest.mark.parametrize("key", DEMO_KEYS)
def test_every_showcase_demo_mints_on_house_creds(anon_client, key):
    client, seen = anon_client
    r = client.get(f"/api/token/{key}")
    assert r.status_code == 200, f"{key}: {r.status_code} {r.text}"
    assert r.json()["token"] == "guest-token"
    assert seen[f"demo:{key}"] == HOUSE


def test_anonymous_calling_is_advertised(anon_client):
    client, _seen = anon_client
    assert client.get("/api/workshop/numbers").json()["anonymous_calling"] is True


def test_outbound_still_requires_the_visitors_own_space(anon_client):
    """The whole point of the house fallback is that it covers inbound ONLY.
    Outbound spends the space owner's money and uses their caller ID."""
    client, _seen = anon_client
    r = client.post("/api/workshop/callme", json={"phone": "+15551234567"})
    assert r.status_code == 403
    assert r.json()["detail"]["needs_connected"] is True


def test_missing_house_space_explains_itself(anon_client, monkeypatch):
    """With no house space the endpoint must still 403 — but with a message
    that names the cause, instead of the frontend's bare "no token"."""
    client, _seen = anon_client
    settings = client.app.state.settings
    monkeypatch.setattr(settings, "sw_host", "")
    r = client.get("/api/relay/config?route=hello")
    assert r.status_code == 403
    detail = r.json()["detail"]
    assert detail["needs_connected"] is True
    assert "Space" in detail["error"]


def test_one_session_can_try_every_live_demo(anon_client):
    """The per-session token cap must exceed the number of dialable demos.

    This is the constraint that actually bites a visitor: the default was 5
    against 8 demos, so working down the rail hit a 429 at the sixth. Deriving
    the expectation from the registry means adding demos re-fails this test
    rather than silently shrinking how much of the portal is reachable.
    """
    client, _seen = anon_client
    from experiences.registry import EXPERIENCES
    dialable = [e["key"] for e in EXPERIENCES
                if e.get("live") and not e.get("hidden")
                and e.get("provisionable") is not False]
    assert client.app.state.settings.token_rate_limit > len(dialable), (
        f"per-session cap {client.app.state.settings.token_rate_limit} does not "
        f"cover {len(dialable)} dialable demos")
    for key in dialable:
        r = client.get(f"/api/token/{key}")
        assert r.status_code == 200, f"{key} hit a limit: {r.status_code} {r.text}"


def test_per_ip_budget_holds_a_shared_room(anon_client):
    """The per-IP limit is keyed on the public IP, so a workshop room, office
    or classroom shares one budget. It has to hold an audience, not a person."""
    settings = anon_client[0].app.state.settings
    assert settings.token_ip_rate_limit >= 100, (
        "per-IP cap is a per-room budget behind NAT; too low locks out a "
        "whole workshop after a handful of attendees")
    assert settings.token_global_rate_limit >= settings.token_ip_rate_limit
