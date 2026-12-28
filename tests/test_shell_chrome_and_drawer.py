"""Shell chrome height, drawer dismissal, the FAB label, and the hosted-app
dial fix.

Four separate things, all on the gallery shell:

1. Hosted demos were sized with `calc(100vh - 105px)` -- a hard-coded guess at
   the status strip + topbar height. Under-measure it and the page grows past
   the viewport, the sticky topbar rides up over the iframe, and the top of the
   demo is clipped behind the header. The height is now measured at runtime.
2. The Event Log panel shrinks back to its FAB on a click outside, including a
   click inside a hosted demo's iframe (which never reaches the parent
   document, and is exactly where the panel auto-opens).
3. The FAB is labelled "Event Log" (renamed from "Events Log").
4. Hosted apps never cleared the SDK's cached, token-scoped session. They share
   one sessionStorage with the shell and every other demo, so after any earlier
   call in the tab the SDK resumed a session scoped to the WRONG token and the
   dial was rejected -- "cabby does not dial". Fixed once in the shared bridge.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


@pytest.fixture(scope="module")
def shell_js():
    return (WEB / "shell.js").read_text()


@pytest.fixture(scope="module")
def styles():
    return (WEB / "styles.css").read_text()


@pytest.fixture(scope="module")
def shell_html():
    return (ROOT / "templates" / "shell.html").read_text()


@pytest.fixture(scope="module")
def bridge():
    return (WEB / "apps" / "_bridge.js").read_text()


# -- 1. the chrome height is measured, not guessed ------------------------

def test_iframe_height_no_longer_hardcodes_the_chrome(styles):
    assert "calc(100vh - 105px)" not in styles
    assert "var(--shell-chrome" in styles


def test_the_shell_uses_the_same_measured_chrome_as_the_iframe(styles):
    """There were TWO stale constants for one measurement: .app-frame's 105px
    and .shell's 56px. The second was the actual bug -- with real chrome at
    93px, .shell was 37px taller than the space available, so the page scrolled
    by exactly that much and the sticky topbar rode up over the demo. Verified
    live: overflow went 37px -> 0px and the page no longer scrolls at all."""
    assert "calc(100vh - 56px)" not in styles
    shell = styles[styles.index(".shell{display:grid"):]
    shell = shell[:shell.index("}")]
    assert "var(--shell-chrome" in shell


def test_both_chrome_consumers_agree_on_the_fallback(styles):
    """A mismatched fallback would reintroduce the overlap before the first
    measurement lands."""
    import re
    fallbacks = set(re.findall(r"var\(--shell-chrome,\s*(\d+)px\)", styles))
    assert fallbacks == {"93"}, f"inconsistent chrome fallbacks: {fallbacks}"


def test_iframe_height_uses_dynamic_viewport_units(styles):
    """100vh ignores mobile browser UI and clips the same way."""
    assert "100dvh - var(--shell-chrome" in styles


def test_chrome_height_is_measured_from_both_bars(shell_js):
    assert "syncChromeHeight" in shell_js
    assert ".sw-statusbar" in shell_js and ".topbar" in shell_js
    assert "getBoundingClientRect().height" in shell_js
    assert "--shell-chrome" in shell_js


def test_chrome_height_is_remeasured_when_it_can_change(shell_js):
    """Fonts land after first paint, the status strip is injected by a
    deferred script and grows when its creds chip populates, and the topbar
    nav wraps on resize."""
    for hook in ("'load'", "'resize'", "document.fonts", "ResizeObserver"):
        assert hook in shell_js


def test_a_zero_measurement_never_collapses_the_frame(shell_js):
    """The status strip is absent on the first pass; writing 0px would size
    the iframe to the whole viewport and reintroduce the overlap."""
    assert "if (h > 0)" in shell_js


def test_the_header_stays_legible_over_scrolling_content(styles):
    """The topbar is sticky, so page content passes under it. At 0.72 alpha a
    bright demo showed through and the brand lockup became unreadable."""
    topbar = styles[styles.index(".topbar { display: flex"):]
    topbar = topbar[:topbar.index("}")]
    assert "rgba(11,11,20,0.94)" in topbar


# -- 2. click outside shrinks the panel ----------------------------------

def test_outside_click_collapses_the_shell_drawer(shell_js):
    assert "setDrawerOpen(false)" in shell_js
    assert "drawer.contains(e.target)" in shell_js


def test_outside_click_uses_pointerdown_not_click(shell_js):
    """So the panel is gone before the click lands on what is underneath."""
    assert "document.addEventListener('pointerdown'" in shell_js


def test_the_toggle_itself_is_not_treated_as_outside(shell_js):
    assert "drawerToggle.contains(e.target)" in shell_js


def test_a_click_inside_a_hosted_demo_also_collapses_it(shell_js, bridge):
    """iframe clicks never reach the parent document, and the drawer
    AUTO-opens over hosted demos -- so without this relay the one place it
    opens by itself is the one place clicking outside could not dismiss it."""
    assert "'sw_click'" in bridge
    assert "sw_click" in shell_js


def test_the_iframe_click_relay_cannot_be_swallowed(bridge):
    """Capture phase, so an app handler calling stopPropagation does not eat
    the signal."""
    idx = bridge.index("'pointerdown'")
    assert "true" in bridge[idx:idx + 220]


def test_the_relay_still_validates_the_message_origin(shell_js):
    assert "e.origin !== location.origin" in shell_js


def test_open_and_close_go_through_one_path(shell_js):
    """Auto-open must not set drawer.hidden directly: that skips the stored
    size, so an auto-opened drawer would ignore the size the user dragged."""
    assert "function setDrawerOpen(open)" in shell_js
    assert shell_js.count("drawer.hidden = !open") == 1


def test_workshop_event_log_also_collapses_on_an_outside_click():
    workshop = (ROOT / "templates" / "workshop.html").read_text()
    assert "function setExpanded(expanded)" in workshop
    assert 'document.addEventListener("pointerdown"' in workshop
    assert "log.contains(e.target)" in workshop


# -- 3. the FAB label ----------------------------------------------------

def test_fab_is_labelled_event_log(shell_html):
    # Was "Events Log"; renamed to match the workshop's own panel so the same
    # control has one name on every surface (see section 5 below).
    assert ">Event Log</button>" in shell_html
    # All earlier labels must stay gone.
    assert ">Events Log</button>" not in shell_html
    assert ">Tools</button>" not in shell_html
    assert "System Directed AI Log" not in shell_html


def test_the_fab_is_a_pill_so_the_label_is_not_clipped(styles):
    fab = styles[styles.index(".tools-drawer-toggle{"):]
    fab = fab[:fab.index("}")]
    assert "border-radius:999px" in fab
    assert "width:" not in fab, "a fixed width would clip the longer label"


# -- 4. hosted apps can dial again ---------------------------------------

def test_bridge_clears_the_stale_token_scoped_session(bridge):
    assert "clearStaleSession" in bridge
    for key in ("ci-SAT", "pt-SAT", "as-SAT"):
        assert key in bridge


def test_the_clear_happens_before_the_client_is_constructed(bridge):
    """After construction is too late -- the SDK resumes the cached session
    during construction."""
    # @signalwire/js v4: the bridge subclasses the SDK class, so "before
    # construction" means before super() in the subclass constructor.
    ctor = bridge[bridge.index("constructor()"):]
    ctor = ctor[:ctor.index("Bridged.__sw_bridged")]
    assert ctor.index("clearStaleSession()") < ctor.index("super(")


def test_the_clear_also_sweeps_namespaced_sdk_keys(bridge):
    assert "'@signalwire'" in bridge


def test_storage_failures_cannot_break_dialing(bridge):
    """sessionStorage throws outright in some locked-down contexts; that must
    not stop the call."""
    fn = bridge[bridge.index("function clearStaleSession"):]
    fn = fn[:fn.index("\n  }")]
    assert "try {" in fn and "catch" in fn


def test_every_dialing_hosted_app_loads_the_bridge():
    """pathfinder is the one app without it, and the one app that never
    constructs a SignalWire client."""
    apps = sorted(p for p in (WEB / "apps").iterdir() if p.is_dir())
    for app in apps:
        index = app / "index.html"
        entry = app / "app.js"
        if not index.exists() or not entry.exists():
            continue
        dials = "SignalWire.SignalWire" in entry.read_text()
        bridged = "_bridge.js" in index.read_text()
        assert dials <= bridged, (
            f"{app.name} constructs a SignalWire client but does not load "
            "_bridge.js, so it cannot clear the stale session and will fail "
            "to dial after any earlier call in the tab")


# -- 5. one label, and the workshop log opens itself on a tool call -------
#
# The FAB read "Events Log" on the gallery shell while the workshop's own
# panel read "Event log", so the same control had two names depending on which
# surface you were on. Both are "Event Log" now.
#
# The workshop panel also stayed collapsed while tool calls streamed into it:
# a visitor on step 2 asked Sigmond for the weather, get_weather(city: Phoenix)
# landed in a panel shrunk to a 48x48 FAB, and nothing said to look there. The
# gallery shell already auto-opened its drawer on hosted-app events; the
# workshop had no equivalent.


@pytest.fixture(scope="module")
def workshop_html():
    return (ROOT / "templates" / "workshop.html").read_text()


def test_shell_and_workshop_agree_on_the_label(shell_html, workshop_html):
    assert ">Event Log</button>" in shell_html
    assert ">Event Log</span>" in workshop_html
    # The two old spellings must be gone from both surfaces, or the label
    # drifts apart again the moment someone copies the nearest example.
    for surface, html in (("shell", shell_html), ("workshop", workshop_html)):
        assert "Events Log" not in html, f"{surface} still says 'Events Log'"
        assert "Event log" not in html, f"{surface} still says 'Event log'"


def test_workshop_log_auto_opens_on_a_tool_call(workshop_html):
    """A tool call must expand the panel when it is collapsed, and the
    expand/collapse path has to be reachable from the live-event handler --
    setExpanded must not be trapped inside init()."""
    assert "function setExpanded(expanded)" in workshop_html
    body = workshop_html[workshop_html.index("function addLiveEntry(e, entry)"):]
    body = body[:body.index("function renderWidget()")]
    assert "setExpanded(true)" in body, (
        "addLiveEntry does not expand the panel, so a tool call still lands in "
        "a collapsed FAB")
    assert "is-collapsed" in body, (
        "addLiveEntry must only open an already-collapsed panel, not re-assert "
        "open on every event")


def test_workshop_log_does_not_auto_open_on_rest_traffic(workshop_html):
    """/api/space, /api/setup/status and friends fire on page load. Opening on
    those would pop the panel open before the visitor has done anything, so
    only the tool-call path (addLiveEntry) may expand it."""
    body = workshop_html[workshop_html.index("function addEntry(ev)"):]
    body = body[:body.index("function addLiveEntry")]
    assert "setExpanded(true)" not in body, (
        "the REST-entry path expands the panel; only tool calls should")
