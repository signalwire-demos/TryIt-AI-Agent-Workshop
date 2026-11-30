"""/api/token/{experience} rate-limit and quota behavior, retained verbatim
across the M8 BYO rewrite (minting now happens on the visitor's own
connected space via swx.provision, not the app's own SW project via the
since-deleted swx.fabric -- see tests/test_token_byo.py for the
new-contract coverage).
"""
from fastapi.testclient import TestClient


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


def test_token_requires_connected_space(client):
    assert client.get("/api/token/ginos").status_code == 403


def test_token_success(client, monkeypatch):
    _connect(client, monkeypatch)
    _patch_provision(monkeypatch)
    r = client.get("/api/token/ginos")
    assert r.status_code == 200
    data = r.json()
    assert data["token"] == "tok" and data["address"] == "/x"


def test_failed_mint_does_not_consume_quota(client, monkeypatch):
    import pytest
    from swx import provision
    _connect(client, monkeypatch)
    client.app.state.settings.token_rate_limit = 2
    # First request succeeds: establishes the session cookie and uses slot 1.
    _patch_provision(monkeypatch)
    assert client.get("/api/token/ginos").status_code == 200

    def boom(creds, address_id):
        raise RuntimeError("guest token upstream failure")
    monkeypatch.setattr(provision, "mint_guest_token", boom)
    r = client.get("/api/token/ginos")
    assert r.status_code == 502

    # The failed mint must NOT have consumed the one remaining quota slot.
    monkeypatch.setattr(provision, "mint_guest_token", lambda creds, addr_id: "tok")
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


def test_token_ip_limit_survives_cookie_reset(_app, monkeypatch):
    """A client that discards its cookie each request must still be limited."""
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    _patch_provision(monkeypatch)
    _app.state.settings.token_ip_rate_limit = 2

    def fresh_request():
        # A brand-new TestClient per request means no cookie jar carries
        # over, so session-scoped quota alone would never trigger here, and
        # each one must (re)connect its own session's space before minting.
        with TestClient(_app, base_url="https://testserver") as c:
            c.post("/api/space/connect", json={
                "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"},
                headers={"x-forwarded-for": "9.9.9.9"})
            return c.get("/api/token/ginos", headers={"x-forwarded-for": "9.9.9.9"})

    assert fresh_request().status_code == 200
    assert fresh_request().status_code == 200
    assert fresh_request().status_code == 429


def test_token_global_ceiling(_app, monkeypatch):
    """Different IPs and sessions share one process-wide ceiling."""
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    _patch_provision(monkeypatch)
    _app.state.settings.token_global_rate_limit = 1

    def fresh_request(ip):
        with TestClient(_app, base_url="https://testserver") as c:
            c.post("/api/space/connect", json={
                "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"},
                headers={"x-forwarded-for": ip})
            return c.get("/api/token/ginos", headers={"x-forwarded-for": ip})

    assert fresh_request("1.1.1.1").status_code == 200
    assert fresh_request("2.2.2.2").status_code == 429
