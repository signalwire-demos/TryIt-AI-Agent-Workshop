"""Page-level assertions for the M10 front-door swap: "/" now serves the
workshop SPA and the demo gallery shell moved to "/experiences". Full
gallery-shell behavior is covered by tests/test_pages.py, tests/test_shell.py,
etc. -- this file only pins the swap itself."""


def test_root_serves_workshop_spa(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "Sigmond" in r.text
    assert "SHOWCASE_SESSION_ID" in r.text


def test_experiences_serves_gallery_shell(client):
    r = client.get("/experiences")
    assert r.status_code == 200
    assert 'class="shell-main"' in r.text


def test_experience_key_route_unchanged(client):
    # Exercised on a visible live entry: the concierge is hidden and 404s
    # (see tests/test_pages.py).
    r = client.get("/experiences/sidecar")
    assert r.status_code == 200
    assert "sidecar/app.js" in r.text


def test_experience_partial_route_unchanged(client):
    r = client.get("/experiences/sidecar/partial")
    assert r.status_code == 200


def test_workshop_spa_has_no_shared_account_or_outbound_capstone_markers(client):
    """M11: the ported workshop SPA must be wired to the merged backend's
    always-per-attendee model. The donor's shared-workshop-account endpoints
    and its outbound-calls-you capstone card must be fully deleted, not just
    dead code -- grep the rendered page for their signatures."""
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    for marker in (
        "WORKSHOP_SHARED_ACCOUNT",
        "/api/account",
        "/api/credentials",
        "/api/own/numbers",
        "/api/own/use-number",
        "/api/agent/numbers",
        "/api/verify/needed",
        "/api/outbound/call",
        "capstone-card",
        "updateCapstoneGate",
        "window._account",
    ):
        assert marker not in html, f"stale donor marker still present: {marker}"
    # The credential gate must speak the merged backend's contract.
    assert "/api/space/connect" in html
    assert "/api/space" in html


# ---------------------------------------------------------------------------
# The always-present demo menu lives in the shared left nav drawer: every
# surface loads nav-drawer.js, and the demo list itself travels over
# /api/nav so static pages render the
# identical menu.
# ---------------------------------------------------------------------------


def test_workshop_and_shell_load_the_shared_drawer(client):
    for path in ("/", "/experiences"):
        html = client.get(path).text
        assert 'id="nav-burger"' in html
        assert "/static/nav-drawer.js" in html
        # The right-side overlay is fully retired, not just hidden.
        assert 'id="overlay-root"' not in html
        assert 'id="overlay-toggle"' not in html


def test_nav_api_lists_rail_group_experiences(client):
    keys = {i["key"] for g in client.get("/api/nav").json()["groups"] for i in g["items"]}
    assert "ginos" in keys
    assert "sidecar" in keys


def test_nav_api_omits_the_hidden_concierge(client):
    """"Meet your guide" is hidden, so it must be gone from the drawer's demo
    list entirely -- not merely unlinked."""
    keys = {i["key"] for g in client.get("/api/nav").json()["groups"] for i in g["items"]}
    assert "concierge" not in keys


def test_nav_drawer_has_no_agents_showcase_row(client):
    """The gallery-root row (/experiences) is pulled from the menu. The page
    still serves, because every demo row deep-links into it."""
    js = client.get("/static/nav-drawer.js").text
    # The rendered ROW, not the prose: a comment explaining the removal
    # mentions the old title by name.
    assert 'title: "SignalWire Showcase"' not in js
    assert 'href: "/experiences", exact: true' not in js
    assert 'title: "SignalWire SDK Workshop"' in js
    assert client.get("/experiences").status_code == 200


def test_nav_api_sidecar_row_is_live_and_marked_house_only(client):
    """The Sales Copilot's SWML bridges to a peer at a same-space address, so
    it runs on the house space for everyone. The row links like any other
    live demo and only carries a note explaining whose space it uses."""
    items = [i for g in client.get("/api/nav").json()["groups"] for i in g["items"]]
    sidecar = next(i for i in items if i["key"] == "sidecar")
    assert not sidecar.get("disabled")
    assert sidecar["href"] == "/experiences#/sidecar"
    assert sidecar["note"] == "runs on our Space"
    # Never badged as the visitor's: nothing is provisioned into their space.
    assert sidecar["claimed"] is False


def test_nav_api_live_entry_links_to_shell_hash_route(client):
    # Was asserted on the concierge, which is hidden now and absent from /api/nav.
    items = [i for g in client.get("/api/nav").json()["groups"] for i in g["items"]]
    ginos = next(i for i in items if i["key"] == "ginos")
    assert ginos["href"] == "/experiences#/ginos"
    assert "external" not in ginos


def test_nav_api_has_no_linkout_entries(client):
    # cabby/cinebot moved from pure external link-outs to in-shell hosted
    # apps (live + hosted_ui), and workshop -- the only other candidate --
    # is `hidden` since M13 (it's now the site landing page), so rail_groups()
    # excludes it from /api/nav entirely. No entry currently exercises the
    # nav's external=True link-out branch for a registry demo. The one
    # link-out is the "Learn the SDK" section's SignalWire Recipes row, and
    # its workshop row is the landing page, not the hidden registry entry.
    items = [i for g in client.get("/api/nav").json()["groups"] for i in g["items"]]
    assert [i["key"] for i in items if i.get("external")] == ["recipes"], items
    workshop = [i for i in items if i["key"] == "workshop"]
    assert workshop == [{"key": "workshop", "title": "SignalWire SDK Workshop",
                         "thumb": "🎓", "href": "/"}]


def test_nav_api_cabby_and_cinebot_nav_to_in_shell_hash_route(client):
    items = [i for g in client.get("/api/nav").json()["groups"] for i in g["items"]]
    for key in ("cabby", "cinebot"):
        entry = next(i for i in items if i["key"] == key)
        assert entry["href"] == f"/experiences#/{key}"
        assert "external" not in entry


def test_nav_api_external_frame_entry_links_to_shell_hash_route(client):
    # external_frame entries (postpromptviewer) mount cross-origin inside the
    # shell's own iframe -- the drawer must send them through the in-shell
    # hash route like a live/spotlight entry, not out via target="_blank".
    from experiences.registry import get
    items = [i for g in client.get("/api/nav").json()["groups"] for i in g["items"]]
    ppv = next(i for i in items if i["key"] == "postpromptviewer")
    assert ppv["href"] == "/experiences#/postpromptviewer"
    assert "external" not in ppv
    assert get("postpromptviewer")["external_frame"] is True


def test_nav_api_claimed_key_shows_badge(client, monkeypatch):
    from swx import creds as credsmod
    from swx import provision

    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})
    monkeypatch.setattr(provision, "ensure_handler", lambda creds, key, settings, query=None: {
        "resource_id": "res-1", "address_id": "addr-1", "address": "/public/showcase-ginos"})
    monkeypatch.setattr(provision, "mint_guest_token", lambda creds, addr_id: "guest-tok")
    # Badged on ginos rather than the concierge, which is hidden now and so
    # never appears in /api/nav to carry a badge at all.
    assert client.get("/api/token/ginos").status_code == 200

    items = [i for g in client.get("/api/nav").json()["groups"] for i in g["items"]]
    assert next(i for i in items if i["key"] == "ginos")["claimed"] is True
    assert next(i for i in items if i["key"] == "cabby")["claimed"] is False
