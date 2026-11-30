import re
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
CSS = WEB / "styles.css"


def _static_srcs_missing_version(html: str) -> list[str]:
    """JS/CSS static assets only -- images and other static files are out
    of scope for cache-busting."""
    srcs = re.findall(r'<script[^>]+src="(/static/[^"]+\.js[^"]*)"', html)
    srcs += re.findall(r'<link[^>]+href="(/static/[^"]+\.css[^"]*)"', html)
    return [src for src in srcs if "?v=" not in src]


def test_native_page_static_scripts_are_version_busted(client):
    # bobbys and afterhours are hosted-UI now (Tasks 6-7): /experiences/<key>
    # redirects to the real signalwire-demos page, which has no showcase
    # /static/*.js script tags to version-bust. The concierge used to stand in
    # and is hidden now; assistant_live still renders the legacy template.
    resp = client.get("/experiences/assistant_live")
    assert resp.status_code == 200
    assert _static_srcs_missing_version(resp.text) == []


def test_spotlight_js_exists():
    assert (WEB / "spotlight.js").is_file()


def test_orb_js_exists():
    assert (WEB / "orb.js").is_file()


def test_orb_js_served(client):
    assert client.get("/static/orb.js").status_code == 200


def test_sidecar_app_js_exists():
    assert (WEB / "sidecar" / "app.js").is_file()


def test_sidecar_app_js_served(client):
    assert client.get("/static/sidecar/app.js").status_code == 200


def test_veronica_app_js_exists():
    assert (WEB / "veronica" / "app.js").is_file()


def test_assistant_app_js_exists():
    assert (WEB / "assistant" / "app.js").is_file()


def test_palette_tokens_present():
    text = CSS.read_text()
    for token in ["--sw-blue:", "--sw-bluelt:", "--sw-mag:", "--sw-purp:", "--sw-bg:"]:
        assert token in text, token


def test_styleguide_root_tokens_match_official_values():
    # Style-alignment pass: the shell/gallery chrome's :root must carry the
    # exact SignalWire styleguide token values (brand hexes, dark surfaces,
    # and the canonical border/foreground tokens), not drifted or aliased
    # substitutes. --sw-turquoise was previously retired to var(--sw-bluelt)
    # (rendering blue); it's restored here to the true brand turquoise.
    text = CSS.read_text()
    assert "--bg-page: #0e0e18;" in text
    assert "--sw-turquoise: #40E0D0;" in text
    assert "--border-strong: rgba(255,255,255,0.20);" in text
    assert "--fg-subtle: #73737e;" in text
    for hexval in ["#044EF4", "#F72A72", "#601BE6", "#40E0D0", "#FFD700"]:
        assert hexval in text, hexval


def test_shell_classes_present():
    text = CSS.read_text()
    for cls in [".shell", ".topbar", ".shell-main", ".ov-hero", ".ov-console"]:
        assert cls in text, cls


def test_showcase_call_has_destroy():
    js = (WEB / "showcase-call.js").read_text()
    assert "destroy()" in js
    assert "removeEventListener('beforeunload'" in js or 'removeEventListener("beforeunload"' in js


def test_demo_modules_use_call_destroy():
    # Every module that constructs ShowcaseCall must tear it down with
    # destroy(), not bare disconnect(), in its own destroy path.
    # blackjack, guacamole, ginos, bobbys, afterhours, and utility are
    # excluded: they are hosted verbatim in an iframe and never construct
    # the showcase's own ShowcaseCall.
    for rel in ["concierge.js", "sidecar/app.js"]:
        js = (WEB / rel).read_text()
        if "new ShowcaseCall" in js:
            assert ".destroy()" in js, rel


def test_observability_tiles_avoid_innerhtml():
    # Task 11 step 1: tile rendering must build DOM nodes, not interpolate
    # into innerHTML. The static empty-timeline string literal is fine.
    js = (WEB / "observability.js").read_text()
    assert "metrics.innerHTML" not in js
    assert "metrics.replaceChildren" in js
    assert "createElement('div')" in js


def test_assistant_dates_are_relative():
    # Task 11 step 2: no hardcoded calendar dates baked into the scripted
    # tour so the replay never books a day that has already passed.
    js = (WEB / "assistant" / "app.js").read_text()
    assert "2026-07-22" not in js
    assert "2026-07-24" not in js
    assert "function isoDay(offset)" in js
    assert "Thursday's" not in js
    assert "Friday at ten" not in js


def test_base_html_matches_shell_font_and_brand():
    base = (Path(__file__).resolve().parent.parent / "templates" / "base.html").read_text()
    shell = (Path(__file__).resolve().parent.parent / "templates" / "shell.html").read_text()
    assert "family=Outfit:" in base
    assert "◆ SignalWire Showcase" in base
    assert "?v={{ asset_v }}" in base
    # Font link should match shell.html's exactly (same font stack).
    base_font_line = next(line for line in base.splitlines() if "fonts.googleapis.com" in line)
    shell_font_line = next(line for line in shell.splitlines() if "fonts.googleapis.com" in line)
    assert base_font_line.strip() == shell_font_line.strip()


def test_concierge_uses_idle_video_placeholder():
    # Task 11 step 4: switch static-PNG placeholders to a video-idle-clip
    # pattern now that each demo's own idle mp4 asset exists. afterhours is
    # hosted-UI now (Task 7); its own idle-mp4 placeholder swap is covered
    # by test_afterhours_hosted_ui_has_no_generic_placeholder below.
    #
    # concierge/Sigmond's own idle clip is the 2026 CDN idle clip, not
    # guacamole's sigmond_cc_idle.mp4 (that mismatch was a live bug -- see
    # tests/test_partials.py::test_concierge_placeholder_matches_agent_idle_video,
    # which pins the same fact against the rendered partial).
    concierge = (WEB / "concierge.js").read_text()
    assert "2026_sigmond_idle_1080.mp4" in concierge
    assert "guacamole/sigmond_cc_idle.mp4" not in concierge
    assert '<img src="/static/sigmond.png"' not in concierge


def test_blackjack_hosted_ui_has_no_generic_placeholder():
    # Blackjack is now the real signalwire-demos UI (hosted verbatim in an
    # iframe): the live dealer video streams straight into #video-container,
    # so there is no separate idle-mp4/placeholder-photo swap to check.
    blackjack = (WEB / "apps" / "blackjack" / "app.js").read_text()
    assert '<img src="/static/sigmond.png"' not in blackjack


def test_guacamole_hosted_ui_has_no_generic_placeholder():
    # Guacamole is now the real signalwire-demos UI (hosted verbatim in an
    # iframe): its own logo.png placeholder ships alongside app.js, so there
    # is no generic showcase placeholder-photo swap to check.
    guacamole = (WEB / "apps" / "guacamole" / "app.js").read_text()
    assert '<img src="/static/sigmond.png"' not in guacamole


def test_ginos_hosted_ui_has_no_generic_placeholder():
    # Gino's Pizza is now the real signalwire-demos UI (hosted verbatim in
    # an iframe): its own logo.png ships alongside app.js, so there is no
    # generic showcase placeholder-photo swap to check.
    ginos = (WEB / "apps" / "ginos" / "app.js").read_text()
    assert '<img src="/static/sigmond.png"' not in ginos


def test_bobbys_hosted_ui_has_no_generic_placeholder():
    # Bobby's Table is now the real signalwire-demos UI (hosted verbatim in
    # an iframe): its own sigmond_pc.png/mp4 assets ship alongside app.js, so
    # there is no generic showcase placeholder-photo swap to check.
    bobbys = (WEB / "apps" / "bobbys" / "app.js").read_text()
    assert '<img src="/static/sigmond.png"' not in bobbys


def test_afterhours_hosted_ui_has_no_generic_placeholder():
    # AfterHours HVAC is now the real signalwire-demos UI (Task 7, hosted
    # verbatim in an iframe): its own sigmond_pc.png/mp4 assets ship
    # alongside app.js, so there is no generic showcase placeholder-photo
    # swap to check.
    afterhours = (WEB / "apps" / "afterhours" / "app.js").read_text()
    assert '<img src="/static/sigmond.png"' not in afterhours


def test_shell_has_no_stale_hosted_ui_script_tags():
    # ginos, guacamole, bobbys, afterhours, and utility are hosted verbatim
    # in an iframe (/apps/<key>/) and never register window.SHOWCASE_DEMOS, so
    # the shell must not unconditionally load their old /static/<key>/app.js
    # (or ginos's pizza-renderer.js helper) on every page -- those 404 once
    # the old ported copies are removed from web/<key>/.
    shell = (Path(__file__).resolve().parent.parent / "templates" / "shell.html").read_text()
    assert "/static/ginos/app.js" not in shell
    assert "/static/ginos/pizza-renderer.js" not in shell
    assert "/static/guacamole/app.js" not in shell
    assert "/static/bobbys/app.js" not in shell
    assert "/static/afterhours/app.js" not in shell
    assert "/static/utility/app.js" not in shell
    # The agent's asset base + wait_file assets are still legitimately served
    # from web/ginos/ via the generic /static mount and must remain.
    assert "GINOS_ASSET_BASE" in shell


def test_utility_hosted_ui_has_no_generic_placeholder():
    # Volt Electric is now the real signalwire-demos UI (Task 8), hosted
    # verbatim in an iframe: it is a dashboard-only app with its own
    # styles.css, so there is no generic showcase placeholder-photo swap
    # to check.
    utility = (WEB / "apps" / "utility" / "app.js").read_text()
    assert '<img src="/static/sigmond.png"' not in utility
