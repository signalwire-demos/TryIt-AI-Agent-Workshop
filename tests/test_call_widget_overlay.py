"""The workshop finale's browser call widget: modal overlay, one video pane.

Shaped after the official <sw-call-widget> (modal). These pin
the contract points that are easy to regress silently, and the call-hygiene
properties that must survive any future edit to the widget.

Scope note: this widget is mounted by templates/workshop.html ONLY (the
"Call Sigmond from your browser" finale card). The other call surfaces use
web/showcase-call.js and are deliberately untouched.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def widget_js():
    return (ROOT / "web" / "call-widget.js").read_text()


@pytest.fixture(scope="module")
def workshop_html():
    return (ROOT / "templates" / "workshop.html").read_text()


# -- the overlay ----------------------------------------------------------

def test_widget_is_served(client):
    assert client.get("/static/call-widget.js").status_code == 200


def test_only_the_workshop_mounts_this_widget(workshop_html):
    """If another page ever adopts it, that is a deliberate decision that
    should break this test first."""
    users = [p.name for p in (ROOT / "templates").glob("*.html")
             if "call-widget.js" in p.read_text()]
    assert users == ["workshop.html"]
    assert "ShowcaseCallWidget.mount" in workshop_html


def test_overlay_is_a_real_dialog(widget_js):
    assert 'setAttribute("role", "dialog")' in widget_js
    assert 'setAttribute("aria-modal", "true")' in widget_js


def test_overlay_is_appended_to_body(widget_js):
    # Not into the card: a card's overflow/stacking context would clip it.
    assert "document.body.appendChild(modal)" in widget_js


def test_overlay_geometry_matches_the_proven_pp_modal_pattern(workshop_html):
    """body[data-page="workshop"] sets `zoom: 0.8`, which changes the
    containing block for position: fixed. .pp-modal is the geometry already
    known to survive that on this page, so the call overlay reuses it."""
    assert "body[data-page=\"workshop\"] { zoom: 0.8; }" in workshop_html
    for rule in (".scw-modal { position: fixed; inset: 0;",
                 ".pp-modal { position: fixed; inset: 0;"):
        assert rule in workshop_html
    # The overlay must stack above the post-prompt modal (z-index 9500), since
    # the finale modal is opened by the widget's own onEnded.
    assert "z-index: 9600" in workshop_html


def test_escape_ends_the_call_rather_than_just_hiding_the_overlay(widget_js):
    """A dismissable overlay over a live call would leave no way to hang up."""
    assert 'if (ev.key === "Escape") { ev.preventDefault(); stop(state); return; }' in widget_js


def test_focus_is_trapped_and_restored(widget_js):
    assert "function trapTab(state, ev)" in widget_js
    assert "state.lastFocus = document.activeElement" in widget_js


# -- one video pane, not two ---------------------------------------------

def test_the_sdk_media_sink_is_hidden_so_only_one_pane_shows(widget_js, workshop_html):
    """rootElement still gets a real element (this bundle renders media into
    it), but a hidden one; the remote stream is mirrored into the single
    visible <video>. That is what makes the pane count one."""
    assert "rootElement: state.sdkSink" in widget_js
    assert ".scw-sdk-sink { position: absolute; width: 1px; height: 1px;" in workshop_html


def test_the_visible_pane_is_the_widgets_own_single_video(widget_js):
    assert "state.remoteVideo.srcObject = remote" in widget_js
    # The fallback promotes at most the FIRST sdk video, leaving any self-view
    # behind in the hidden sink.
    assert 'var v = state.sdkSink.querySelector("video");' in widget_js


def test_idle_reset_removes_any_video_that_is_not_ours(widget_js):
    # Otherwise a promoted SDK element accumulates across dials -> two panes.
    # "Ours" is now two elements, not one: the remote pane and the self-view.
    # Asserted on the guard rather than the whole line so adding another of
    # our own elements does not read as this protection being removed.
    idx = widget_js.index("var extras = state.videoEl.querySelectorAll")
    body = widget_js[idx:idx + 400]
    assert "extras[i] !== state.remoteVideo" in body
    assert "extras[i] !== state.selfVideo" in body
    assert "extras[i].remove()" in body


# -- no caption pane ------------------------------------------------------

def test_the_stage_has_no_caption_pane(widget_js, workshop_html):
    """The caption track never filled in on a live call, so the pane was
    removed rather than left as an empty box promising something it does not
    do. Nothing about the caption DATA changed: the Live Wire feed still
    carries its server-built `caption` field (tests/test_call_captions.py),
    so restoring the pane later needs no server work."""
    for token in ("scw-cap", "CAPTIONS", "MAX_CAPTION_ROWS", "capSeen"):
        assert token not in widget_js, f"caption UI still in the widget: {token}"
    assert "scw-cap" not in workshop_html, "caption pane CSS still in the page"


def test_the_stage_is_one_column_now_that_the_caption_pane_is_gone(workshop_html):
    """The video pane was sharing a two-column grid with the captions; left
    alone it would keep rendering at 1.6/2.6 of the modal width beside a gap.

    Also pins the rule to a SINGLE definition: it was declared twice, so
    editing the first copy alone changed nothing."""
    assert workshop_html.count("  .scw-stage {") == 1
    idx = workshop_html.index("  .scw-stage {")
    rule = workshop_html[idx:workshop_html.index("}", idx)]
    assert "grid-template-columns: minmax(0, 1fr)" in rule


def test_the_full_width_pane_is_height_capped_so_hangup_needs_no_scroll(workshop_html):
    """Measured on the tunnel before this cap: the pane at full modal width is
    16/9 tall enough that .scw-modal-card (max-height: 90vh, overflow: auto)
    overflowed, and Mute/End call rendered below its visible edge. Hang-up must
    always be available without scrolling.

    The cap is on WIDTH, derived from a height budget, so the 16/9 ratio holds
    and the agent's frame is never cropped."""
    idx = workshop_html.index("  .scw-video {")
    rule = workshop_html[idx:workshop_html.index("}", idx)]
    assert "max-width: calc(58vh * 16 / 9)" in rule
    assert "aspect-ratio: 16 / 9" in rule


def test_agent_sourced_text_never_goes_through_innerhtml(widget_js):
    """Device labels and status text are device- or agent-sourced. The whole
    widget is built with createElement/textContent; a single innerHTML
    assignment here would be an injection surface.

    Matches assignment/insertion, not the bare word, so the comment stating
    this rule does not satisfy the test that enforces it."""
    assert ".innerHTML" not in widget_js
    assert "insertAdjacentHTML" not in widget_js
    assert "outerHTML" not in widget_js


# -- call hygiene must survive the rebuild -------------------------------

def test_asr_dial_params_are_preserved(widget_js):
    """The reason this widget exists instead of the official component."""
    assert "autoGainControl: false" in widget_js
    assert "setInputVolume({ volume: 125 })" in widget_js


def test_hangup_is_available_the_instant_a_call_starts(widget_js):
    assert "state.endBtn.disabled = false;" in widget_js


def test_client_side_auto_hangup_is_under_the_server_cap(widget_js):
    assert "var AUTO_HANGUP_MS = 3 * 60 * 1000;" in widget_js


def test_no_ghost_calls_on_page_teardown(widget_js):
    for ev in ("pagehide", "beforeunload"):
        assert f'global.addEventListener("{ev}", hangupActiveOnTeardown)' in widget_js


def test_lifecycle_events_the_finale_depends_on_are_still_dispatched(widget_js):
    # workshop.html forwards both to Live Wire; nav-drawer.js listens for the
    # second independently, and onEnded drives the post-prompt modal.
    assert 'new CustomEvent("sw-dial")' in widget_js
    assert 'new CustomEvent("sw-call-ended")' in widget_js
    assert "state.opts.onEnded()" in widget_js


def test_overlay_closes_on_a_failed_dial_so_the_error_stays_readable(widget_js):
    """setStatus() writes to the overlay while it is open and to the inline
    line when it is not, so the order here matters: close, then report."""
    body = widget_js[widget_js.index("    } catch (e) {"):]
    assert body.index("resetToIdle(state);") < body.index("setStatus(state, denied")
