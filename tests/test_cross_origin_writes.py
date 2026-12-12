"""A connected visitor's session acts with their own SignalWire credentials,
so no other site may drive it.

SameSite=Lax is not enough here: every *.signalwire.io demo counts as the
same site, so a sibling page's requests carry this app's cookie. Two guards:
the session cookie is __Host- prefixed (a sibling cannot plant one), and any
/api/ write whose Origin is not this host is refused.
"""
import pytest

import sessions


def test_the_session_cookie_cannot_be_planted_by_a_sibling_domain(client):
    r = client.get("/")
    header = r.headers["set-cookie"]
    assert header.startswith("__Host-")
    assert "secure" in header.lower() and "path=/" in header.lower()
    assert "domain=" not in header.lower()


@pytest.mark.parametrize("origin", ["https://evil.signalwire.io",
                                    "https://coffee-shop.signalwire.io", "null"])
def test_a_write_from_another_origin_is_refused(client, origin, monkeypatch):
    called = []
    monkeypatch.setattr("swx.provision.ensure_handler",
                        lambda *a, **k: called.append(1) or {"resource_id": "r", "address": "/x"})
    sid = client.get("/").cookies.get(sessions.COOKIE) or client.cookies.get(sessions.COOKIE)
    sessions.STORE.ensure(sid)["sw_creds"] = {"space": "v.signalwire.com",
                                              "project_id": "p", "token": "t"}
    r = client.post("/api/space/provision/guacamole", headers={"Origin": origin})
    assert r.status_code == 403
    assert not called


def test_a_write_from_this_origin_still_works(client):
    r = client.post("/api/space/disconnect", headers={"Origin": "https://testserver"})
    assert r.status_code == 200


def test_a_write_without_an_origin_header_still_works(client):
    """Server-to-server callers send no Origin; browsers always do cross-origin."""
    assert client.post("/api/space/disconnect").status_code == 200


def test_reads_are_not_affected(client):
    assert client.get("/api/space", headers={"Origin": "https://evil.signalwire.io"}).status_code == 200


def test_only_api_paths_are_guarded(client):
    """Webhooks and agent routes are called by SignalWire, never by a page."""
    r = client.post("/webhooks/postprompt", json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code != 403 or "cross-origin" not in r.text
