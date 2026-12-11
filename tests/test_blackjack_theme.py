"""Blackjack's theme picker and its move to the CDN rc.5 SDK.

Themes: tryit's look from before theming is "default" (what a first visit
gets); upstream's Classic / Midnight / SignalWire (fddfc25) are options. The
choice lives in the visitor's localStorage only.
"""
import pathlib
import re

APP_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "apps" / "blackjack"
HTML = (APP_DIR / "index.html").read_text()
APP_JS = (APP_DIR / "app.js").read_text()

SDK_TAG = ('<script src="https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js" '
           'integrity="sha384-R8RdFKLlJyUIOdefTJ/T6O7+QgBKhRkvB6bHJeYyBl64BZH4IyLkiezGj1Qf2GBz" '
           'crossorigin="anonymous"></script>')
BRIDGE_TAG = '<script src="/apps/_bridge.js"></script>'
THEMES = ["default", "classic", "midnight", "signalwire"]


def test_theme_options_default_first():
    options = re.findall(r'<option value="([\w-]+)"', HTML.split('id="themeSelect"')[1].split("</select>")[0])
    assert options == THEMES


def test_prepaint_and_app_agree_on_the_theme_list_and_default():
    head = HTML.split("<style>")[0]
    assert "var t = 'default';" in head
    assert str(THEMES).replace('"', "'") in head
    assert f"const THEMES = {THEMES!r};".replace('"', "'") in APP_JS
    assert "let current = 'default';" in APP_JS


def test_every_theme_has_a_token_block():
    assert ':root[data-theme="default"],\n        :root[data-theme="classic"] {' in HTML
    for t in ("midnight", "signalwire"):
        assert f':root[data-theme="{t}"] {{' in HTML


def test_default_theme_restores_the_pre_theming_values():
    # Upstream's tokenizing rounded these onto shared tokens; the default
    # theme puts tryit's original literals back (classic keeps upstream's).
    for rule in (
        ':where(:root[data-theme="default"]) .header {\n'
        '            background: linear-gradient(180deg, rgba(0,0,0,0.9) 0%, rgba(0,0,0,0.7) 100%);',
        ':where(:root[data-theme="default"]) .event-time { color: #666; }',
    ):
        assert rule in HTML


def test_theme_is_per_browser_only():
    assert "localStorage.setItem('blackjackTheme', next)" in APP_JS
    # Nothing about the theme is sent to the server.
    assert not re.search(r"fetch\([^)]*theme", APP_JS, re.I)
    assert "theme" not in APP_JS.split("userVariables: {")[1].split("}")[0].lower()


def test_loads_the_shared_cdn_sdk_then_the_bridge():
    assert HTML.count("cdn.signalwire.com/@signalwire/") == 1
    assert SDK_TAG in HTML and BRIDGE_TAG in HTML
    assert HTML.index(SDK_TAG) < HTML.index(BRIDGE_TAG) < HTML.index('src="app.js')


def test_vendored_sdk_is_gone():
    assert not (APP_DIR / "signalwire.js").exists()
    assert 'src="signalwire.js"' not in HTML


def test_app_uses_the_rc_api():
    assert "new SW.SignalWire(new SW.StaticCredentialProvider({ token: currentToken }))" in APP_JS
    assert "client.dial(currentDestination, {" in APP_JS
    assert "receiveVideo: true" in APP_JS and "video: false" in APP_JS
    assert "call.remoteStream$.subscribe" in APP_JS
    assert "call.subscribe('user_event')" in APP_JS
    for gone in ("Fabric(", "roomSession", "room.joined", "room.left", "session.start",
                 "/get_token", "sessionStorage", "setInputVolume", "rootElement:"):
        assert gone not in APP_JS, gone
