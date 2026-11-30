"""Sigmond's remote video must actually reach the <video> element.

What a live call on @signalwire/js 4.0.0-rc.2 shows:

    receivers:  {kind:"video", ready:"live", muted:true}   <- track IS arriving
    <video>:    w:0 h:0, tracks:[{kind:"audio"}]           <- only audio attached

onConnected() reads `call.remoteStream` once (call-widget.js:507). On rc.2 that
stream carries only the audio track at connect time; the video track lives on
the peer connection's receivers and can arrive later still. Reading once and
never re-checking leaves the pane black for the whole call.

A `remoteStream$` observable for the late case does not exist in rc.2 (grep
the CDN bundle: zero occurrences), so code relying on it is dead and
control falls to promoteSdkVideo(), which only moves an element the SDK may
never have rendered.
"""
import json
import pathlib
import shutil
import subprocess

import pytest

_APP_JS = (pathlib.Path(__file__).resolve().parent.parent
           / "web" / "call-widget.js").read_text()

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="needs node to execute the widget JS")


def _js_function(name: str) -> str:
    """Extract one JS function by brace matching, skipping string literals."""
    for opener in (f"async function {name}(", f"function {name}("):
        start = _APP_JS.find(opener)
        if start != -1:
            break
    else:
        raise AssertionError(f"{name} not found in call-widget.js")
    i = _APP_JS.index("{", start)
    depth, quote = 0, ""
    while i < len(_APP_JS):
        ch = _APP_JS[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return _APP_JS[start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces extracting {name}")


_HARNESS = """
class MediaStream {
  constructor(tracks) { this._t = (tracks || []).slice(); }
  getTracks() { return this._t.slice(); }
  getVideoTracks() { return this._t.filter(t => t.kind === 'video'); }
  getAudioTracks() { return this._t.filter(t => t.kind === 'audio'); }
  addTrack(t) { this._t.push(t); }
}

const audio = { kind: 'audio', enabled: true, readyState: 'live' };
// muted:true is what prod actually reports for the remote video track: the
// track exists and no frames have arrived yet. It must still be attached.
const video = { kind: 'video', enabled: true, readyState: 'live', muted: true };

const listeners = {};
let receivers = RECEIVERS;
const pc = {
  getReceivers: () => receivers,
  addEventListener: (ev, fn) => { listeners[ev] = fn; }
};

let played = 0;
const remoteVideo = {
  // The bug as captured: the SDK's remote stream had audio only.
  srcObject: new MediaStream([audio]),
  muted: false,
  play: () => { played++; return Promise.resolve(); }
};

const state = { call: { peer: { instance: pc } }, remoteVideo: remoteVideo, gen: 0 };

FUNCTIONS

ensureRemoteVideo(state);
const first = state.remoteVideo.srcObject.getVideoTracks().length;

// Simulate a video track that only shows up after connect.
LATE_ARRIVAL

console.log(JSON.stringify({
  videoTracksAfterAttach: first,
  videoTracksFinal: state.remoteVideo.srcObject.getVideoTracks().length,
  elementMuted: state.remoteVideo.muted,
  played: played,
  hasTrackListener: typeof listeners.track === 'function'
}));
"""


def _run(receivers: str = "[{ track: audio }, { track: video }]",
         late: str = "") -> dict:
    script = (_HARNESS
              .replace("RECEIVERS", receivers)
              .replace("LATE_ARRIVAL", late)
              .replace("FUNCTIONS", _js_function("ensureRemoteVideo")))
    proc = subprocess.run(["node", "-e", script],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_video_receiver_track_gets_attached():
    """The whole bug: the track is on the receiver and not on the element."""
    out = _run()
    assert out["videoTracksAfterAttach"] >= 1, (
        "remote video track never reached the <video>, so the pane stays black")


def test_element_stays_muted_so_audio_is_not_doubled():
    """Audio rides the separate always-unmuted <audio> sink. If the video
    element unmutes, the caller hears the agent twice."""
    assert _run()["elementMuted"] is True


def test_play_is_called_so_the_pane_is_not_left_paused():
    assert _run()["played"] >= 1


def test_late_arriving_track_still_lands():
    """A live call's video track can be muted:true, meaning frames have not
    started. A track added after connect must not be missed."""
    out = _run(
        receivers="[{ track: audio }]",
        late="receivers = [{ track: audio }, { track: video }];"
             " if (listeners.track) listeners.track({});")
    assert out["hasTrackListener"] is True, (
        "nothing listens for tracks that arrive after connect")
    assert out["videoTracksFinal"] >= 1, (
        "a video track arriving after connect never reached the element")


def test_no_receivers_is_survivable():
    """A voice-only call has no video receiver. That must not throw."""
    out = _run(receivers="[{ track: audio }]")
    assert out["videoTracksAfterAttach"] == 0
