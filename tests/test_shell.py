import html
def test_shell_static_assets_carry_version(client):
    html = client.get("/experiences").text
    assert "/static/styles.css?v=" in html
    assert "/static/shell.js?v=" in html
    assert "/static/showcase-call.js?v=" in html


def test_home_renders_shell(client):
    from experiences.registry import EXPERIENCES
    r = client.get("/experiences")
    assert r.status_code == 200
    t = r.text
    assert 'id="demo-mount"' in t
    assert '/static/shell.js' in t
    # The left rail is gone (2026-07-27); SHOWCASE_DEMO_KEYS is now the
    # source of truth shell.js uses to validate deep-link hashes, so every
    # live demo key must appear there (hidden entries, like sidecar_customer,
    # are real live agents but never listed).
    assert "SHOWCASE_DEMO_KEYS" in t
    for e in EXPERIENCES:
        if e["live"] and not e.get("hidden"):
            assert f'"{e["key"]}"' in t
    # group header present
    assert "AI agents at work" in t


def test_overview_content(client):
    r = client.get("/experiences")
    t = r.text
    assert 'data-demo="__overview__"' in t
    assert "Real AI agents, live in your browser" in t          # approved lead
    assert "SYSTEM-DIRECTED AI" in t                             # story slab
    assert "the model handles language" in t.lower()
    assert "2026_sigmond_talking_1080.mp4" in t                  # live console video
    assert 'data-goto="guacamole"' in t                          # teaser jumps to a demo


def test_overview_index_lists_every_experience_once(client):
    # The full demo index is registry-driven: every non-hidden EXPERIENCES
    # key appears exactly once, as a data-goto button (live/spotlight) or an
    # external anchor (hosted link-out) -- never both, never missing. Hidden
    # entries (sidecar_customer) never appear on the index at all.
    from experiences.registry import EXPERIENCES

    t = client.get("/experiences").text
    for e in EXPERIENCES:
        if e.get("hidden"):
            continue
        if e["live"] or e.get("spotlight") or e.get("external_frame"):
            assert t.count(f'data-goto="{e["key"]}"') >= 1, e["key"]
        else:
            assert e["external_url"] in t, e["key"]
        # say_this / code_answers pairing renders on the index card
        assert e["say_this"] in html.unescape(t), e["key"]   # Jinja escapes apostrophes
        assert e["code_answers"] in html.unescape(t), e["key"]
    # untruncated taglines: rail no longer slices to 34 chars. Must come from a
    # VISIBLE entry -- the first long tagline in EXPERIENCES belongs to the
    # concierge, which is hidden and so correctly absent from the index.
    long_tagline = next(e["tagline"] for e in EXPERIENCES
                        if len(e["tagline"]) > 34 and not e.get("hidden"))
    assert long_tagline in t


def test_overview_index_status_markers_and_a11y(client):
    # cabby/cinebot moved from hosted external link-outs to live in-app
    # agents, and the one entry that used to render the "hosted external"
    # card (workshop) is `hidden` since it became the site landing page
    # (M13). No non-hidden entry hits that branch anymore, so idx-ext-ring
    # no longer renders anywhere on the index -- idx-live (live demos) and
    # idx-tour-ring (spotlight tours) still do.
    from experiences.registry import EXPERIENCES

    assert not any(
        not e.get("live") and not e.get("spotlight") and not e.get("external_frame")
        and not e.get("hidden")
        for e in EXPERIENCES
    ), "a non-hidden hosted-external entry exists; idx-ext-ring should render again"

    t = client.get("/experiences").text
    assert 'class="idx-live"' in t
    assert 'class="idx-tour-ring"' in t
    assert 'class="idx-ext-ring"' not in t
    assert 'aria-hidden="true"' in t                             # ticker hidden from a11y tree


def test_overview_home_band_and_footer(client):
    t = client.get("/experiences").text
    assert "Connect your space" in t
    assert "Get the code on GitHub" in t
    assert "https://tryit.signalwire.com" in t
    assert "the programmable communications cloud" in t


def test_shell_js_listens_for_hashchange():
    from pathlib import Path

    js = (Path(__file__).parent.parent / "web" / "shell.js").read_text()
    assert "hashchange" in js
    assert "replaceState" not in js


def test_shell_loads_tool_dock_before_shell_js(client):
    """shell.js picks ToolDock over ToolConsole for the drawer, so the dock
    must already be defined when it runs."""
    html = client.get("/experiences").text
    assert "/static/tool-dock.js" in html
    assert html.index("/static/tool-dock.js") < html.index("/static/shell.js")


def test_dock_styles_give_the_source_a_dark_ground_and_scroll():
    """The card's `pre` had no rules at all -- no ground, no padding, no
    overflow -- which is why 110-character handler lines clipped mid-token."""
    from pathlib import Path
    css = (Path(__file__).resolve().parent.parent / "web" / "styles.css").read_text()
    block = css[css.index(".dock-src {"):]
    assert "overflow-x: auto" in block
    assert "#1e1e1f" in block
