"""The Fleet page's per-demo on/off switches (experiences/demo_toggles.py).

A demo switched off must vanish from every surface a visitor reaches -- the
menu, the shell's deep-link list, its page, its hosted app document and its
token -- and come back on all of them when switched on again. The switch
itself must only be reachable by an admin, from the admin's own origin.
"""
import pytest

from experiences import demo_toggles

AUTH = ("admin@sw.com", "adminpw")
JSON_HEADERS = {"Content-Type": "application/json"}


@pytest.fixture(autouse=True)
def _fresh_cache():
    demo_toggles.invalidate()
    yield
    demo_toggles.invalidate()


def _toggle(client, key, enabled, **kw):
    headers = {**JSON_HEADERS, **kw.pop("headers", {})}
    return client.post("/admin/fleet/toggle", json={"key": key, "enabled": enabled},
                       headers=headers, auth=kw.pop("auth", AUTH), **kw)


def _nav_keys(client):
    return {i["key"] for g in client.get("/api/nav").json()["groups"] for i in g["items"]}


# ---------------------------------------------------------------- the switch

def test_switching_needs_admin_auth(client):
    r = client.post("/admin/fleet/toggle", json={"key": "guacamole", "enabled": False})
    assert r.status_code == 401
    assert "guacamole" in _nav_keys(client)


def test_a_cross_origin_request_is_refused(client):
    r = _toggle(client, "guacamole", False, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert "guacamole" in _nav_keys(client)


def test_a_form_post_is_refused(client):
    """A cross-site <form> cannot send JSON; refusing anything else closes
    the door the browser's cached basic auth would otherwise leave open."""
    r = client.post("/admin/fleet/toggle", data={"key": "guacamole", "enabled": "false"},
                    auth=AUTH)
    assert r.status_code == 415
    assert "guacamole" in _nav_keys(client)


@pytest.mark.parametrize("body", [{"key": "guacamole"}, {"key": "guacamole", "enabled": "no"},
                                  {"key": 5, "enabled": False}])
def test_a_malformed_body_is_refused(client, body):
    r = client.post("/admin/fleet/toggle", json=body, headers=JSON_HEADERS, auth=AUTH)
    assert r.status_code == 400


@pytest.mark.parametrize("key", ["sidecar_customer", "pathfinder_ivr", "qa_caller", "nope"])
def test_hidden_plumbing_and_unknown_keys_cannot_be_switched(client, key):
    """The hidden buyer, the phone tree and the QA caller exist for other
    demos; switching one off would break the demo that depends on it."""
    assert _toggle(client, key, False).status_code == 404


def test_only_visible_demos_are_switchable():
    from experiences.registry import EXPERIENCES
    keys = set(demo_toggles.toggleable_keys())
    assert not keys & {e["key"] for e in EXPERIENCES if e.get("hidden")}
    assert {"guacamole", "chess", "coffee_shop", "santa"} <= keys


# ---------------------------------------------------------- what it switches

def test_off_removes_the_demo_everywhere_and_on_restores_it(client):
    assert _toggle(client, "guacamole", False).json() == {"key": "guacamole", "enabled": False}

    assert "guacamole" not in _nav_keys(client)
    shell = client.get("/experiences").text
    assert '"guacamole"' not in shell.split("SHOWCASE_DEMO_KEYS", 1)[1].split("];", 1)[0]
    assert client.get("/experiences/guacamole", follow_redirects=False).status_code == 404
    for path in ("/apps/guacamole/", "/apps/guacamole", "/apps/guacamole/index.html"):
        assert client.get(path, follow_redirects=False).status_code == 404, path
    # The page's assets keep serving, so a tab already open is not broken mid-call.
    assert client.get("/apps/guacamole/app.js").status_code == 200
    # Past the credentials dependency, the switch is what refuses the mint.
    import sessions
    client.app.dependency_overrides[sessions.require_inbound_creds] = lambda: {"fake": True}
    try:
        r = client.get("/api/token/guacamole")
        assert r.status_code == 503 and "not available" in r.text
    finally:
        client.app.dependency_overrides.clear()
    # Other demos are untouched.
    assert "ginos" in _nav_keys(client)
    assert client.get("/apps/ginos/").status_code == 200

    assert _toggle(client, "guacamole", True).status_code == 200
    assert "guacamole" in _nav_keys(client)
    assert client.get("/apps/guacamole/").status_code == 200
    assert client.get("/experiences/guacamole", follow_redirects=False).status_code != 404


def test_an_off_demo_keeps_its_agent_registered(client):
    """Off is a visitor-facing switch, not a teardown: a call already in
    progress still reaches its SWAIG handlers."""
    _toggle(client, "guacamole", False)
    r = client.post("/agents/guacamole", json={}, auth=("x", "y"))
    assert r.status_code != 404


def test_the_fleet_page_shows_each_switch_state(client):
    _toggle(client, "chess", False)
    page = client.get("/admin/fleet", auth=AUTH).text
    chess = page.split('data-key="chess"', 1)[1][:200]
    guac = page.split('data-key="guacamole"', 1)[1][:200]
    assert "checked" not in chess.split(">", 1)[0]
    assert "checked" in guac.split(">", 1)[0]
    assert "is-off" in page


def test_the_choice_survives_a_cold_cache(client):
    """Stored in the database, so a new process (a redeploy) sees it."""
    _toggle(client, "santa", False)
    demo_toggles.invalidate()
    assert demo_toggles.is_off("santa")


def test_an_unreadable_database_leaves_every_demo_on(client, monkeypatch):
    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(demo_toggles, "_load", boom)
    demo_toggles.invalidate()
    assert demo_toggles.disabled_keys() == frozenset()
    assert "guacamole" in _nav_keys(client)


def test_the_fleet_page_loads_the_script_that_saves_the_switch(client):
    """The switches are plain checkboxes; without admin.js a flip only moves
    on screen and never reaches the server (shipped that way once)."""
    from pathlib import Path
    page = client.get("/admin/fleet", auth=AUTH).text
    assert '<script src="/static/admin.js' in page
    js = (Path(__file__).resolve().parent.parent / "web" / "admin.js").read_text()
    assert ".adm-demo-toggle" in js and "/admin/fleet/toggle" in js
