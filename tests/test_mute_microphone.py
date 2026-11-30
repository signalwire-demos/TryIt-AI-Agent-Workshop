"""Muting the microphone must actually mute it, on every call surface.

Two guarantees are pinned here.

1. `showcase-call.js` looks for the local audio track in
   `roomSession.peer.localStream` as well as `roomSession.localStream` and the
   peer connection's senders; the reference demos call out the peer path as
   the one that "actually works" (web/apps/santa/app.js:348). If every lookup
   misses, toggleMute() must not flip the button to "Unmute", or the UI shows
   the mic as muted while it is live. A mute control that lies is worse than
   no mute control.

2. The workshop's call widget has a mute control.

There is no JS unit runner in this repo, so the contract is asserted at the
source level, matching tests/test_demo_module_contract.py.
"""
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"


@pytest.fixture(scope="module")
def showcase_call():
    return (WEB / "showcase-call.js").read_text()


@pytest.fixture(scope="module")
def widget():
    return (WEB / "call-widget.js").read_text()


# -- showcase-call.js: find the track, and never lie ----------------------

def test_local_track_lookup_includes_peer_local_stream(showcase_call):
    """The path the reference demos rely on. Without it, builds that expose
    the mic only as peer.localStream cannot be muted at all."""
    assert "this.roomSession.peer.localStream" in showcase_call


def test_local_track_lookup_tries_all_three_sources(showcase_call):
    body = showcase_call[showcase_call.index("getLocalAudioTracks()"):]
    body = body[:body.index("\n  toggleMute()")]
    assert "this.roomSession.localStream" in body
    assert "peer.localStream" in body
    assert "getSenders" in body


def test_mute_does_not_report_success_when_no_track_was_found(showcase_call):
    """If the lookup comes up empty the button must NOT claim the mic is
    muted -- that is the exact 'cannot mute microphone' symptom."""
    assert "_applyMuteToTracks" in showcase_call, (
        "toggleMute should apply via a helper that reports whether it worked")
    body = showcase_call[showcase_call.index("toggleMute()"):]
    body = body[:body.index("teardownDeviceRow()")]
    # The state flip has to be conditional on the apply succeeding.
    assert "if (!applied)" in body or "if (applied)" in body, (
        "toggleMute flips _muted unconditionally, so a failed mute still "
        "renders as 'Unmute'")


def test_failed_mute_is_surfaced_to_the_user(showcase_call):
    body = showcase_call[showcase_call.index("toggleMute()"):]
    body = body[:body.index("teardownDeviceRow()")]
    assert "Could not mute" in body


# -- the workshop widget needs a mute control at all ---------------------

def test_widget_has_a_mute_button(widget):
    assert "scw-mute" in widget


def test_widget_mute_is_wired_to_a_handler(widget):
    assert "toggleMute" in widget


def test_widget_mute_uses_the_same_three_source_lookup(widget):
    body = widget[widget.index("function localAudioTracks"):]
    body = body[:body.index("function toggleMute")]
    assert "localStream" in body
    assert "peer.localStream" in body
    assert "getSenders" in body


def test_widget_mute_reflects_state_for_screen_readers(widget):
    assert 'setAttribute("aria-pressed"' in widget


def test_widget_mute_resets_between_calls(widget):
    """A muted call must not leave the next dial silently muted."""
    body = widget[widget.index("function resetToIdle"):]
    body = body[:body.index("function teardownCallResources")]
    assert "muted" in body.lower()


def test_widget_mute_survives_a_device_switch(widget):
    """Switching mic hands back an enabled track by default; a muted user
    must stay muted. showcase-call.js already does this via
    _reapplyMuteState -- the widget needs the same."""
    body = widget[widget.index("async function switchMic"):]
    body = body[:body.index("function resetToIdle")]
    assert "reapplyMute" in body or "applyMute" in body
