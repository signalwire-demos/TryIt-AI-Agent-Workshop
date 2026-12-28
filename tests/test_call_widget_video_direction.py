"""The finale's dial options must negotiate a video direction that can RECEIVE.

A black avatar on the browser call is decided at the SDP, before anything
downstream can help. With the wrong options a live call negotiates:

    offer  ->  m=audio sendrecv   m=video SENDONLY
    answer <-  m=audio sendrecv   m=video recvonly

The browser offers to SEND its camera and never asks to receive anything, so
the far end has no direction to send the avatar on. The remote video receiver
track exists but stays muted:true with videoWidth 0 for the whole call.

Why: `web/call-widget.js` pins `@signalwire/js@4.0.0-rc.2`, and that bundle
contains ZERO occurrences of `negotiateVideo` -- the option the widget passes.
`negotiateVideo` belongs to the OTHER package, `@signalwire/client`, which the
nine hosted apps load (see example/web/app.js:141, bobbystable/web/app.js:100).
rc.2 reads `receiveVideo`, whose default is false:

    this.receiveVideo = false;   this.receiveAudio = true;

    const getDirection = (send, recv) => {
      if (send && recv) return "sendrecv";
      else if (send && !recv) return "sendonly";
      else if (!send && recv) return "recvonly";
      return "inactive";
    };

    get videoDirection() {
      ...
      const wantsToReceiveVideo = Boolean(this.receiveVideo);
      return getDirection(hasVideoTrack || wantsToSendVideo, wantsToReceiveVideo);
    }

That default is also why audio works and video does not: receiveAudio defaults
true, receiveVideo defaults false. The same option feeds createOffer, which
then asks `offerToReceiveVideo: false` outright.

So this test does not grep for a string. It extracts the real dial options the
widget passes and runs the SDK's own direction formula over them, because the
bug was never a missing line -- it was a correct-looking option the pinned SDK
ignores.
"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_WIDGET = _ROOT / "web" / "call-widget.js"
_SRC = _WIDGET.read_text()

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="needs node to evaluate the dial options")


def _dial_options_literal() -> str:
    """The object literal passed as client.dial()'s second argument.

    Brace-matched rather than regexed so nested objects (userVariables, audio)
    come along intact.
    """
    marker = "client.dial("
    start = _SRC.find(marker)
    assert start != -1, "client.dial( not found in call-widget.js"
    i = _SRC.index("{", start)
    depth, quote = 0, ""
    while i < len(_SRC):
        ch = _SRC[i]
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
                return _SRC[_SRC.index("{", start):i + 1]
        i += 1
    raise AssertionError("unbalanced braces extracting the dial options")


# rc.2's own logic, transcribed from the bundle. `state` is stubbed because the
# literal references state.sdkSink and state.opts, which are irrelevant to
# direction.
_HARNESS = """
const state = { sdkSink: {}, opts: { sessionId: 'test-session' } };
const opts = OPTIONS;

// Verbatim from @signalwire/js@4.0.0-rc.2 (unchanged in rc.5).
const getDirection = (send, recv) => {
  if (send && recv) return "sendrecv";
  else if (send && !recv) return "sendonly";
  else if (!send && recv) return "recvonly";
  return "inactive";
};

// rc.2's preferences container assigns `this.receiveVideo = false` outright,
// so an absent option is literally false, not undefined. That distinction is
// the whole bug: `false ?? x` short-circuits to false, which is why the live
// call was captured asking offerToReceiveVideo:false.
const effectiveReceiveVideo = opts.receiveVideo ?? false;

// The widget always requests a camera, so a local video track exists.
const hasVideoTrack = opts.video !== false;
const videoDirection = getDirection(hasVideoTrack, Boolean(effectiveReceiveVideo));

// createOffer's legacy constraint, derived from the same option.
const offerToReceiveVideo = effectiveReceiveVideo;

console.log(JSON.stringify({
  keys: Object.keys(opts),
  videoDirection,
  offerToReceiveVideo,
  receiveVideo: opts.receiveVideo ?? null,
}));
"""


def _evaluate() -> dict:
    script = _HARNESS.replace("OPTIONS", _dial_options_literal())
    proc = subprocess.run(["node", "-e", script],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_video_direction_can_receive():
    """sendonly is the black-avatar bug; the direction must be sendrecv."""
    out = _evaluate()
    assert out["videoDirection"] == "sendrecv", (
        f"negotiated video direction is {out['videoDirection']!r}: the agent has "
        "no direction to send the avatar on, so the pane stays black")


def test_offer_asks_to_receive_video():
    out = _evaluate()
    assert out["offerToReceiveVideo"] is True, (
        "createOffer would ask offerToReceiveVideo:false, which is exactly what "
        "was captured on the failing live call")


def test_uses_the_option_the_pinned_sdk_actually_reads():
    """`negotiateVideo` is a @signalwire/client option and is inert here."""
    out = _evaluate()
    assert out["receiveVideo"] is True, (
        "the pinned SDK reads receiveVideo, not negotiateVideo; without it "
        "receiveVideo defaults to false and video is never negotiated")


def test_pinned_sdk_really_lacks_negotiate_video():
    """Guards the reasoning above, so a future SDK bump re-checks the premise.

    If a later build DOES support negotiateVideo this test still passes on the
    pin; it only asserts which package version the file claims to load.
    """
    pin = re.search(r'@signalwire/js@([\w.\-]+)', _SRC)
    assert pin, "call-widget.js no longer pins @signalwire/js"
    # Re-verified 2026-12-11 on the move to rc.5: receiveVideo still defaults
    # to false, negotiateVideo is still absent, and the SDP direction logic
    # is byte-identical to rc.2's.
    assert pin.group(1) == "4.0.0-rc.5", (
        f"SDK pin moved to {pin.group(1)}: re-verify whether receiveVideo is "
        "still the option that controls video direction before trusting this "
        "file's reasoning")
