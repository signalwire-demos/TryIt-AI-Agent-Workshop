"""M8: /api/token/{experience} mints on the VISITOR's connected space (BYO),
retiring the anonymous own-space mode. /api/relay/config gets the same
treatment for the four Sigmond workshop slugs.
"""
import pytest


def _connect(client, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})


def _patch_provision(monkeypatch, address="/public/showcase-ginos",
                      address_id="addr-1", resource_id="res-1"):
    from swx import provision
    calls = {}

    def fake_ensure_handler(creds, key, settings):
        calls["ensure_handler"] = (creds, key)
        return {"resource_id": resource_id, "address_id": address_id, "address": address}

    def fake_mint_guest_token(creds, addr_id):
        calls["mint_guest_token"] = (creds, addr_id)
        return "guest-tok-byo"

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure_handler)
    monkeypatch.setattr(provision, "mint_guest_token", fake_mint_guest_token)
    return calls


def test_token_requires_connected_space(client):
    r = client.get("/api/token/ginos")
    assert r.status_code == 403
    # No house space in this fixture, so inbound has nothing to fall back to.
    # (Inbound is NOT login-gated when a house space exists — see
    # tests/test_inbound_ungated.py and test_inbound_house_creds_from_env.py.)
    detail = r.json()["detail"]
    assert detail["needs_connected"] is True
    assert "Space" in detail["error"]


def test_token_success_provisions_and_mints_on_visitor_space(client, monkeypatch):
    _connect(client, monkeypatch)
    calls = _patch_provision(monkeypatch)
    r = client.get("/api/token/ginos")
    assert r.status_code == 200
    body = r.json()
    assert body == {"token": "guest-tok-byo", "address": "/public/showcase-ginos"}
    # Provisioned on the VISITOR's own creds, not the app's own SW project.
    assert calls["ensure_handler"][0]["project_id"] == "p-1"
    assert calls["ensure_handler"][1] == "ginos"
    assert calls["mint_guest_token"] == ({"space": "demo.signalwire.com",
                                          "project_id": "p-1", "token": "tok-1"}, "addr-1")


def test_token_records_claim_once(client, monkeypatch):
    import db
    from models import EngagementEvent
    _connect(client, monkeypatch)
    _patch_provision(monkeypatch)
    assert client.get("/api/token/ginos").status_code == 200
    assert client.get("/api/token/ginos").status_code == 200

    s = db.SessionLocal()
    try:
        events = s.query(EngagementEvent).filter_by(event_type="demo_claimed",
                                                     experience="ginos").all()
    finally:
        s.close()
    assert len(events) == 1  # claimed only recorded once, not per mint


def test_token_sidecar_not_provisionable_is_503(client, monkeypatch):
    """sidecar is `provisionable: False` -- its SWML bridges to a
    same-space-only hidden agent, so a visitor's own space would strand it."""
    _connect(client, monkeypatch)
    _patch_provision(monkeypatch)
    r = client.get("/api/token/sidecar")
    assert r.status_code == 503


def test_token_hidden_experience_is_503(client, monkeypatch):
    _connect(client, monkeypatch)
    _patch_provision(monkeypatch)
    r = client.get("/api/token/sidecar_customer")
    assert r.status_code == 503


def test_token_unknown_experience_is_503(client, monkeypatch):
    _connect(client, monkeypatch)
    _patch_provision(monkeypatch)
    r = client.get("/api/token/not-a-real-key")
    assert r.status_code == 503


def test_token_wraps_signalwire_error(client, monkeypatch):
    from swx import provision
    from signalwire.rest._base import SignalWireRestError
    _connect(client, monkeypatch)

    def boom(creds, key, settings):
        raise SignalWireRestError(401, {"secret_token": "tok-1", "message": "bad auth"}, "/x", "GET")
    monkeypatch.setattr(provision, "ensure_handler", boom)
    r = client.get("/api/token/ginos")
    assert r.status_code == 502
    assert r.json()["detail"].startswith("SignalWire error:")
    assert "tok-1" not in r.text
    assert "bad auth" not in r.text


def test_token_failed_mint_does_not_consume_quota(client, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    client.app.state.settings.token_rate_limit = 2
    _patch_provision(monkeypatch)
    assert client.get("/api/token/ginos").status_code == 200

    def boom(creds, addr_id):
        raise RuntimeError("boom")
    monkeypatch.setattr(provision, "mint_guest_token", boom)
    r = client.get("/api/token/ginos")
    assert r.status_code == 502

    _patch_provision(monkeypatch)
    assert client.get("/api/token/ginos").status_code == 200


def test_token_rate_limited(client, monkeypatch):
    _connect(client, monkeypatch)
    _patch_provision(monkeypatch)
    client.app.state.settings.token_rate_limit = 2
    assert client.get("/api/token/ginos").status_code == 200
    assert client.get("/api/token/ginos").status_code == 200
    r = client.get("/api/token/ginos")
    assert r.status_code == 429
    assert r.json()["retry_after_minutes"] >= 1


# ---- N1: hosted-UI iframe demos still resolve through the BYO endpoint ----

def test_guacamole_token_requires_connected_space(client):
    r = client.get("/api/token/guacamole")
    assert r.status_code == 403
    # No house space in this fixture, so inbound has nothing to fall back to.
    # (Inbound is NOT login-gated when a house space exists — see
    # tests/test_inbound_ungated.py and test_inbound_house_creds_from_env.py.)
    detail = r.json()["detail"]
    assert detail["needs_connected"] is True
    assert "Space" in detail["error"]


def test_guacamole_token_provisions_via_ensure_handler(client, monkeypatch):
    """The verbatim iframe app.js calls this endpoint directly (not through
    showcase-call.js); the response shape must stay exactly {token, address}
    so that untouched frontend keeps working."""
    _connect(client, monkeypatch)
    _patch_provision(monkeypatch, address="/public/showcase-guacamole", address_id="addr-2")
    r = client.get("/api/token/guacamole")
    assert r.status_code == 200
    assert set(r.json().keys()) == {"token", "address"}
    assert r.json() == {"token": "guest-tok-byo", "address": "/public/showcase-guacamole"}


# ---- /api/relay/config: the four Sigmond workshop slugs -----------------

def test_relay_config_requires_connected_space(client):
    r = client.get("/api/relay/config", params={"route": "complete"})
    assert r.status_code == 403
    # No house space in this fixture, so inbound has nothing to fall back to.
    # (Inbound is NOT login-gated when a house space exists — see
    # tests/test_inbound_ungated.py and test_inbound_house_creds_from_env.py.)
    detail = r.json()["detail"]
    assert detail["needs_connected"] is True
    assert "Space" in detail["error"]


def test_relay_config_calls_ensure_workshop_handler(client, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    calls = {}

    def fake_ensure_workshop_handler(creds, slug, settings, session_id, **kw):
        calls["args"] = (creds, slug, session_id)
        return {"resource_id": "res-w", "address_id": "addr-w", "address": "/public/showcase-workshop-complete"}

    def fake_mint_guest_token(creds, addr_id):
        calls["mint"] = (creds, addr_id)
        return "guest-tok-workshop"

    monkeypatch.setattr(provision, "ensure_workshop_handler", fake_ensure_workshop_handler)
    monkeypatch.setattr(provision, "mint_guest_token", fake_mint_guest_token)
    r = client.get("/api/relay/config", params={"route": "complete"})
    assert r.status_code == 200
    assert r.json() == {"token": "guest-tok-workshop", "destination": "/public/showcase-workshop-complete"}
    # /api/relay/config mints the token for the IN-BROWSER call, the only
    # channel that can carry video, so the finale resolves to Complete
    # Sigmond's video variant. Asking for route=complete is still correct from
    # the caller's side -- the visitor picks a VERSION, not a channel.
    assert calls["args"][1] == "complete-video"
    assert calls["mint"] == (calls["args"][0], "addr-w")


@pytest.mark.parametrize("slug", ["hello", "tool", "skills", "complete"])
def test_relay_config_accepts_all_four_buddy_slugs(client, monkeypatch, slug):
    from swx import provision
    _connect(client, monkeypatch)
    monkeypatch.setattr(provision, "ensure_workshop_handler",
                        lambda creds, s, settings, sid, **kw: {"resource_id": "r", "address_id": "a",
                                                               "address": "/public/x"})
    monkeypatch.setattr(provision, "mint_guest_token", lambda creds, addr_id: "tok")
    r = client.get("/api/relay/config", params={"route": slug})
    assert r.status_code == 200


def test_relay_config_unknown_route_is_400(client, monkeypatch):
    _connect(client, monkeypatch)
    r = client.get("/api/relay/config", params={"route": "not-a-slug"})
    assert r.status_code == 400
