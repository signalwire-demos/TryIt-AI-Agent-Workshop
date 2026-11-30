"""The call bar's mute button must actually stop outgoing audio.

Why this file executes JavaScript instead of grepping for it: a mute failure
here is a control-flow bug. A source-grep test can only assert that the
track-level fallback is *present* in the source, and it can be present and
still unreachable.

The Fabric SDK wraps CallSession in a Proxy (client/src/unified/utils/
validationProxy.ts) whose `get` trap returns a function for every key in
validationsMap, `audioMute` included. So `typeof call.audioMute === "function"`
is true even when the caller holds no mute capability, and the proxy's
validator throws CapabilityError before the command is ever sent. Our guest
tokens (swx/fabric.py::create_guest_token) request only allowed_addresses and
expire_at, so that capability is never granted and the throw is guaranteed.

These tests run the real function against a call object that behaves the way a
guest-token call actually behaves, so "the button does nothing in prod" is a
test failure rather than a support ticket.
"""
import json
import pathlib
import shutil
import subprocess
import textwrap

import pytest

_WORKSHOP_HTML = (pathlib.Path(__file__).resolve().parent.parent
                  / "templates" / "workshop.html").read_text()

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="needs node to execute the call-bar JS")


def _js_function(name: str, optional: bool = False) -> str:
    """Extract one JS function body by brace matching, skipping string literals.

    Brace counting is enough here: these functions carry no braces inside
    comments, and quote skipping covers the string cases.
    """
    for opener in (f"async function {name}(", f"function {name}("):
        start = _WORKSHOP_HTML.find(opener)
        if start != -1:
            break
    else:
        if optional:
            return ""
        raise AssertionError(f"{name} not found in workshop.html")

    i = _WORKSHOP_HTML.index("{", start)
    depth, quote = 0, ""
    while i < len(_WORKSHOP_HTML):
        ch = _WORKSHOP_HTML[i]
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
                return _WORKSHOP_HTML[start:i + 1]
        i += 1
    raise AssertionError(f"unbalanced braces while extracting {name}")


# Every helper _orbToggleMute may lean on. Optional so this file still runs
# (and fails honestly) against a tree where the fix is not applied yet.
def _mute_sources() -> str:
    return "\n".join(filter(None, [
        _js_function("_orbSetLocalMute", optional=True),
        _js_function("_orbToggleMute"),
    ]))


_HARNESS = """
class Element {}
class Btn extends Element {
  constructor() { super(); this.attrs = { "aria-pressed": "false" }; }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
}

const toasts = [];
function showToast(msg, kind) { toasts.push({ msg: msg, kind: kind }); }
const document = { querySelector: function () { return null; } };

function capabilityError(what) {
  const e = new Error("Missing audio " + what + " capability");
  e.name = "CapabilityError";
  return e;
}

const track = { kind: "audio", enabled: true };
const senders = SENDERS_EXPR;

// A guest-token call: the validation proxy exposes audioMute/audioUnmute, and
// both throw CapabilityError because the token carries no mute capability.
// The media shape is injected, because the shape this file originally assumed
// is not the shape prod actually has. See test_real_rc2_shape_* below.
const _voiceOrb = {
  call: Object.assign({
    audioMute: async function () { throw capabilityError("mute"); },
    audioUnmute: async function () { throw capabilityError("unmute"); },
  }, MEDIA_SHAPE),
};

FUNCTIONS

(async () => {
  const btn = new Btn();
  const clicks = CLICKS;
  for (let i = 0; i < clicks; i++) await _orbToggleMute.call(btn);
  console.log(JSON.stringify({
    trackEnabled: track.enabled,
    pressed: btn.getAttribute("aria-pressed"),
    label: btn.getAttribute("aria-label"),
    toasts: toasts.map(t => t.msg),
  }));
})().catch(e => { console.error("HARNESS_ERROR " + (e && e.stack || e)); process.exit(3); });
"""


# A real shape for older builds, so it stays covered, but it is NOT what
# prod serves.
_PEER_SHAPE = "{ peer: { instance: { getSenders: function () { return senders; } } } }"

# The shape a live orb call on rc.2 actually has. `peer` is undefined
# outright; the audio track lives on call.localStream, which is a prototype
# getter. A fix that reads only call.peer is a no-op against it.
_REAL_RC2_SHAPE = ("{ localStream: { getAudioTracks: function () { "
                   "return senders.map(function (s) { return s.track; }); } } }")


def _run(clicks: int = 1, senders_expr: str = "[{ track: track }]",
         media_shape: str = _PEER_SHAPE) -> dict:
    script = (_HARNESS
              .replace("FUNCTIONS", _mute_sources())
              .replace("MEDIA_SHAPE", media_shape)
              .replace("SENDERS_EXPR", senders_expr)
              .replace("CLICKS", str(clicks)))
    proc = subprocess.run(["node", "--input-type=module", "-e", script],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}\n{proc.stdout}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_mute_stops_audio_when_the_sdk_denies_the_capability():
    """The whole bug: audioMute() rejects, and the outgoing track must still
    be disabled. Nothing else stops audio leaving the browser."""
    out = _run(clicks=1)
    assert out["trackEnabled"] is False, (
        "outgoing audio still live after clicking mute: the SDK rejection "
        "skipped the track-level mute")


def test_mute_button_reflects_the_mute_it_achieved():
    out = _run(clicks=1)
    assert out["pressed"] == "true"
    assert out["label"] == "Unmute microphone"


def test_capability_rejection_is_not_surfaced_as_a_failure():
    """A guest token never has this capability. Muting worked locally, so the
    user must not be told it did not."""
    out = _run(clicks=1)
    assert out["toasts"] == [], f"unexpected error toast: {out['toasts']}"


def test_unmute_restores_audio_and_resets_the_button():
    out = _run(clicks=2)
    assert out["trackEnabled"] is True
    assert out["pressed"] == "false"
    assert out["label"] == "Mute microphone"
    assert out["toasts"] == []


def test_missing_audio_sender_reports_honestly():
    """With nothing to mute there is no honest way to show a muted button, so
    the toast is correct here and the button must stay put."""
    out = _run(clicks=1, senders_expr="[]")
    assert out["trackEnabled"] is True
    assert out["pressed"] == "false"
    assert out["toasts"] == ["Could not mute the microphone."]


def test_real_rc2_shape_mute_actually_stops_audio():
    """The shape prod really has: call.localStream, and NO call.peer at all.

    Verified on a live orb call: `call.peer` is `undefined`, while
    `call.localStream` is a MediaStream carrying one audio track. Reading only
    `call.peer.instance.getSenders()` returns false on every click: the toast
    says "Could not mute the microphone." and the caller stays on air with the
    sender still enabled:true.

    Tests that model only peer.instance pass against exactly the shape that
    does not exist. A mute test is only as good as the call object it runs
    against.
    """
    out = _run(clicks=1, media_shape=_REAL_RC2_SHAPE)
    assert out["trackEnabled"] is False, (
        "outgoing audio still live on the real rc.2 shape: _orbSetLocalMute "
        "found no track because it only looks at call.peer.instance")
    assert out["pressed"] == "true"
    assert out["toasts"] == [], f"unexpected error toast: {out['toasts']}"


def test_real_rc2_shape_unmute_restores_audio():
    out = _run(clicks=2, media_shape=_REAL_RC2_SHAPE)
    assert out["trackEnabled"] is True
    assert out["pressed"] == "false"
    assert out["toasts"] == []


def test_mic_switch_reapplies_mute():
    """replaceTrack()/updateMicrophone() hand back an enabled track, so a mic
    change while muted would silently put the caller back on air.

    Structural check: _orbSwitchMic must re-assert mute on both of its paths.
    The function's real body needs getUserMedia and AudioContext, which is
    more browser than this harness earns.
    """
    src = _js_function("_orbSwitchMic")
    assert src.count("_orbSetLocalMute") >= 2 or src.count("_voiceOrb.muted") >= 2, (
        "_orbSwitchMic does not re-apply mute after swapping the audio track")
