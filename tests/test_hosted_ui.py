import re
from pathlib import Path
from fastapi.testclient import TestClient
import app as appmod

def _client():
    return TestClient(appmod.create_server().app)

def test_apps_static_mount_serves_index():
    r = _client().get("/apps/guacamole/")
    assert r.status_code == 200
    assert "smoke" in r.text or "Guacamole" in r.text

def test_registry_marks_hosted_ui():
    from experiences.registry import get
    assert get("guacamole")["hosted_ui"] is True
    assert get("blackjack")["hosted_ui"] is True


def test_hidden_experience_config_404s():
    r = _client().get("/api/experiences/sidecar_customer/config")
    assert r.status_code == 404

def test_shell_renders_iframe_for_hosted_ui():
    js = (Path(appmod.__file__).parent / "web" / "shell.js").read_text()
    assert "app-frame" in js and "/apps/" in js

def test_bridge_snippet_exists_and_posts():
    js = (Path(appmod.__file__).parent / "web" / "apps" / "_bridge.js").read_text()
    assert "postMessage" in js and "sw_event" in js

def test_shell_listens_for_bridge_and_has_drawer():
    js = (Path(appmod.__file__).parent / "web" / "shell.js").read_text()
    assert "sw_event" in js
    html = _client().get("/experiences").text
    assert 'id="tools-drawer"' in html
    assert 'id="tools-drawer-toggle"' in html

def test_shell_has_permanent_drawer_console_fed_by_bridge_events():
    # Task 8 fix-round: window.__drawerConsole is bound once, at shell init,
    # to the drawer's own #console-feed-drawer, and is never rebound per
    # mount -- unlike window.__toolConsole (which tracks whichever native
    # partial's in-page #console-feed is currently mounted). Hosted apps'
    # postMessage bridge events must land in __drawerConsole, not __toolConsole,
    # since hosted mounts have no in-page console at all.
    js = (Path(appmod.__file__).parent / "web" / "shell.js").read_text()
    assert "window.__drawerConsole = new window.ToolConsole(drawerFeed);" in js
    message_listener = js[js.index("window.addEventListener('message'"):js.index("async function show")]
    assert "window.__drawerConsole.handleEvent(e.data.event)" in message_listener


def test_blackjack_serves_real_ui():
    r = _client().get("/apps/blackjack/")
    assert r.status_code == 200
    assert "SignalWire Blackjack" in r.text


def test_blackjack_appjs_rewired():
    js = (Path(appmod.__file__).parent / "web" / "apps" / "blackjack" / "app.js").read_text()
    assert "/api/token/blackjack" in js
    assert "/get_token" not in js


def test_blackjack_index_includes_bridge():
    html = (Path(appmod.__file__).parent / "web" / "apps" / "blackjack" / "index.html").read_text()
    assert "/apps/_bridge.js" in html


def test_guacamole_serves_real_ui():
    r = _client().get("/apps/guacamole/")
    assert r.status_code == 200
    assert "Holy Guacamole" in r.text


def test_guacamole_appjs_rewired():
    js = (Path(appmod.__file__).parent / "web" / "apps" / "guacamole" / "app.js").read_text()
    assert "/api/token/guacamole" in js
    assert "/api/experiences/guacamole/menu" in js
    assert "/get_token" not in js


def test_guacamole_index_relative_and_bridge():
    html = (Path(appmod.__file__).parent / "web" / "apps" / "guacamole" / "index.html").read_text()
    # Relative, so the app works mounted under /apps/guacamole/. A cache-buster
    # query is allowed and wanted: the UI was swapped wholesale for the upstream
    # rebuild, and stale cached copies are the exact failure upstream hit.
    assert 'src="app.js' in html
    assert "/apps/_bridge.js" in html
    assert 'src="/app.js"' not in html


def test_guacamole_appjs_served():
    r = _client().get("/apps/guacamole/app.js")
    assert r.status_code == 200


def test_ginos_serves_real_ui():
    r = _client().get("/apps/ginos/")
    assert r.status_code == 200
    assert "Gino's Pizza" in r.text


def test_ginos_appjs_rewired():
    js = (Path(appmod.__file__).parent / "web" / "apps" / "ginos" / "app.js").read_text()
    assert "/api/token/ginos" in js
    assert "/api/experiences/ginos/menu" in js
    assert "/get_token" not in js


def test_ginos_index_relative_and_bridge():
    html = (Path(appmod.__file__).parent / "web" / "apps" / "ginos" / "index.html").read_text()
    assert 'src="app.js"' in html
    assert 'src="pizza-renderer.js"' in html
    assert "/apps/_bridge.js" in html
    assert 'src="/app.js"' not in html


def test_ginos_assets_served():
    c = _client()
    assert c.get("/apps/ginos/app.js").status_code == 200
    assert c.get("/apps/ginos/pizza-renderer.js").status_code == 200
    assert c.get("/apps/ginos/style.css").status_code == 200


def test_ginos_menu_wrapped():
    r = _client().get("/api/experiences/ginos/menu")
    assert r.status_code == 200
    assert "menu" in r.json()


def test_bobbys_serves_real_ui():
    r = _client().get("/apps/bobbys/")
    assert r.status_code == 200
    assert "Bobby's Table" in r.text


def test_bobbys_appjs_rewired():
    js = (Path(appmod.__file__).parent / "web" / "apps" / "bobbys" / "app.js").read_text()
    assert "/api/token/bobbys" in js
    assert "/api/experiences/bobbys/reservations" in js
    assert "/api/experiences/bobbys/config" in js
    assert "/get_token" not in js


def test_bobbys_index_relative_and_bridge():
    html = (Path(appmod.__file__).parent / "web" / "apps" / "bobbys" / "index.html").read_text()
    assert 'href="bobbystable.png"' in html
    assert "/apps/_bridge.js" in html
    assert 'href="/bobbystable.png"' not in html


def test_bobbys_reservations_grouped():
    r = _client().get("/api/experiences/bobbys/reservations")
    assert r.status_code == 200
    data = r.json()
    assert "reservations" in data and isinstance(data["reservations"], dict)
    assert "total_count" in data
    for reservations in data["reservations"].values():
        for res in reservations:
            if res.get("phone"):
                assert "***" in res["phone"]


def test_bobbys_config():
    r = _client().get("/api/experiences/bobbys/config")
    assert r.status_code == 200
    data = r.json()
    assert "phone_number" in data
    assert data["phone_number"] is None
    assert "company_name" in data


def test_afterhours_serves_real_ui():
    r = _client().get("/apps/afterhours/")
    assert r.status_code == 200
    assert "Wire Heating and Air" in r.text


def test_afterhours_appjs_rewired():
    js = (Path(appmod.__file__).parent / "web" / "apps" / "afterhours" / "app.js").read_text()
    assert "/api/token/afterhours" in js
    assert "/api/experiences/afterhours/requests" in js
    assert "/api/experiences/afterhours/config" in js
    assert "/get_token" not in js


def test_afterhours_index_relative_and_bridge():
    html = (Path(appmod.__file__).parent / "web" / "apps" / "afterhours" / "index.html").read_text()
    assert 'href="afterhours.png"' in html
    assert "/apps/_bridge.js" in html
    assert 'href="/afterhours.png"' not in html


def test_afterhours_requests_shape():
    r = _client().get("/api/experiences/afterhours/requests")
    assert r.status_code == 200
    data = r.json()
    assert "requests" in data and isinstance(data["requests"], list)
    assert "emergency_count" in data
    assert "total_count" in data
    allowlist = {"id", "issue_type", "status", "customer_name", "is_emergency", "created_at"}
    for req in data["requests"]:
        assert set(req) == allowlist
        assert "callback_primary" not in req
        assert "service_address" not in req
        assert "issue_description" not in req


def test_utility_serves_real_ui():
    r = _client().get("/apps/utility/")
    assert r.status_code == 200
    assert "Volt Electric" in r.text


def test_utility_appjs_rewired():
    js = (Path(appmod.__file__).parent / "web" / "apps" / "utility" / "app.js").read_text()
    assert "const API = '/api/experiences/utility'" in js


def test_utility_index_relative():
    html = (Path(appmod.__file__).parent / "web" / "apps" / "utility" / "index.html").read_text()
    assert 'href="styles.css"' in html
    assert 'src="app.js"' in html
    assert 'href="/styles.css"' not in html
    assert 'src="/app.js"' not in html


def test_utility_dashboard_endpoints():
    c = _client()
    for path in ("stats", "customers", "outages", "payments", "phone", "service-requests"):
        r = c.get(f"/api/experiences/utility/api/{path}")
        assert r.status_code == 200, path
    assert c.get("/api/experiences/utility/api/phone").json()["phone_number"] is None
    assert isinstance(c.get("/api/experiences/utility/api/stats").json(), dict)


def test_utility_customers_omit_pin():
    r = _client().get("/api/experiences/utility/api/customers")
    assert r.status_code == 200
    customers = r.json()["customers"]
    assert customers, "expected at least one seeded customer"
    for customer in customers:
        assert "pin" not in customer


def test_no_hosted_app_calls_the_retired_factory():
    """On @signalwire/js v4 (the rc line) `SignalWire.SignalWire` is a CLASS:
    `new SW.SignalWire(new SW.StaticCredentialProvider({token}))`. The retired
    @signalwire/client build exposed an async factory instead, called as
    `await window.SignalWire.SignalWire({token})`; that call on the v4 class
    throws "Class constructor cannot be invoked without 'new'". Pin that no
    port reintroduces it.
    """
    apps = Path(appmod.__file__).parent / "web" / "apps"
    entries = sorted(apps.glob("*/app.js"))
    assert entries, "no hosted app entry scripts found"
    for path in entries:
        src = path.read_text()
        assert "SignalWire.SignalWire({" not in src, (
            f"{path.parent.name}/app.js calls the retired factory; "
            "construct the v4 class with `new` and a StaticCredentialProvider")


def test_every_hosted_app_that_dials_constructs_the_client_with_new():
    """The positive form: an app that dials builds its client with `new` and a
    StaticCredentialProvider, the only credential shape the shared contract
    (and /apps/_bridge.js) supports."""
    apps = Path(appmod.__file__).parent / "web" / "apps"
    for path in sorted(apps.glob("*/app.js")):
        src = path.read_text()
        if ".dial(" not in src:
            continue
        assert re.search(r"new\s+[\w.]*SignalWire\.SignalWire\(", src) or \
            re.search(r"new\s+SW\.SignalWire\(", src), (
            f"{path.parent.name}/app.js dials without constructing the v4 client")
        assert "StaticCredentialProvider" in src, (
            f"{path.parent.name}/app.js does not use StaticCredentialProvider")


def test_guacamole_ships_the_voice_lists_it_fetches():
    """The voice dropdown was empty in production because every vendor file
    404'd: the paths were root-absolute ('/inworld_voices.json') but the app is
    served from the /apps/guacamole/ mount, and two of the four vendor files
    existed in no repo at all. Pin that every path the app fetches resolves.
    """
    import re
    src = (Path(appmod.__file__).parent / "web" / "apps" / "guacamole" / "app.js").read_text()
    files = re.findall(r"\{\s*file:\s*'([^']+)'", src)
    assert files, "no vendor voice files declared in loadVoices()"
    c = _client()
    for f in files:
        assert not f.startswith("/"), (
            f"{f} is root-absolute; the app is mounted at /apps/guacamole/ so it "
            "must be relative or it resolves to the showcase root")
        r = c.get(f"/apps/guacamole/{f}")
        assert r.status_code == 200, f"{f} is not served ({r.status_code})"
        body = r.json()
        assert isinstance(body, list) and body, f"{f} is not a non-empty JSON list"
        for voice in body:
            assert voice.get("voiceId"), f"{f} has an entry with no voiceId"
            assert voice.get("displayName"), f"{f} has an entry with no displayName"


def test_guacamole_default_voice_exists_in_a_shipped_list():
    """DEFAULT_VOICE_ID must be selectable, or a first-time visitor lands on a
    blank selection (selectedIndex -1) even with a populated dropdown."""
    import json
    import re
    guac = Path(appmod.__file__).parent / "web" / "apps" / "guacamole"
    src = (guac / "app.js").read_text()
    default_id = re.search(r"DEFAULT_VOICE_ID\s*=\s*'([^']+)'", src).group(1)
    ids = set()
    for f in re.findall(r"\{\s*file:\s*'([^']+)'", src):
        ids |= {v["voiceId"] for v in json.loads((guac / f).read_text())}
    assert default_id in ids, (
        f"DEFAULT_VOICE_ID {default_id!r} is in none of the shipped vendor lists")
