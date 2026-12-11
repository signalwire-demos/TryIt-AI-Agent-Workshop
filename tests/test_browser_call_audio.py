"""Every browser call dials with the Voice-AI audio defaults.

From voice_ai_call_test.html, and already implemented once in call-widget.js:

  autoGainControl: false   AGC rides the level up and down mid-sentence, which
                           is exactly the variation the ASR pipeline reads as
                           word boundaries. Off keeps the level predictable.
  inputVolume: 125         a flat +25% so a quiet laptop mic still lands in the
                           pipeline's range. Not a getUserMedia constraint --
                           it goes through `setInputVolume()` after connect.
                           NOTE: the @signalwire/js rc bundles the site loads
                           (rc.2, rc.5) have no setInputVolume at all, so on
                           them every boost below is a guarded no-op. They are
                           kept, guarded, for a build that adds it; AGC off is
                           the half that actually applies today.

The showcase dials from three places: the workshop's call-widget.js, the
gallery's showcase-call.js, and ten hosted apps that each carry their own
verbatim upstream dial. _bridge.js already wraps `client.dial` for every
hosted app precisely so a fix lands once instead of ten times, so the volume
boost goes there.

These are source-level assertions on purpose. The defaults are a property of
every dial site in the repo, and a new demo that forgets them is the failure
mode worth catching -- a runtime test would only ever cover the sites it was
told about.
"""
import re
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"

#: Every file that constructs a call. Hosted apps carry upstream code, so this
#: list is derived from what actually dials rather than hand-maintained.
DIAL_SITES = sorted(
    [WEB / "call-widget.js", WEB / "showcase-call.js"]
    + [p for p in WEB.glob("apps/*/app.js")
       if ".dial(" in p.read_text()])


def _src(p):
    return p.read_text()


def test_the_dial_site_list_is_not_silently_empty():
    """A glob that stops matching would make every test below vacuous."""
    names = {p.parent.name if p.name == "app.js" else p.stem for p in DIAL_SITES}
    assert "call-widget" in names and "showcase-call" in names
    assert len(DIAL_SITES) >= 10, sorted(str(p) for p in DIAL_SITES)


@pytest.mark.parametrize("path", DIAL_SITES, ids=lambda p: p.parent.name if p.name == "app.js" else p.stem)
def test_no_dial_site_turns_agc_on(path):
    """`autoGainControl: true` is the defect, wherever it appears."""
    offenders = re.findall(r"autoGainControl\s*:\s*true", _src(path))
    assert not offenders, f"{path} enables AGC"


@pytest.mark.parametrize("path", DIAL_SITES, ids=lambda p: p.parent.name if p.name == "app.js" else p.stem)
def test_every_dial_site_states_its_agc_choice(path):
    """Silence is not the same as off: the SDK's own default is on, so a dial
    site that never names the constraint gets AGC."""
    assert "autoGainControl" in _src(path), f"{path} never sets autoGainControl"


# -- the volume boost, applied once for all ten hosted apps -------------------

def test_the_bridge_boosts_input_volume_for_every_hosted_app():
    src = _src(WEB / "apps" / "_bridge.js")
    assert "setInputVolume" in src
    assert "125" in src


def test_the_bridge_falls_back_to_unity_gain():
    """The SDK documents 0-100; 125 is deliberately over that, so a build that
    rejects it must leave the call working at 100 rather than throwing out of
    the dial wrapper and killing the call."""
    src = _src(WEB / "apps" / "_bridge.js")
    assert "100" in src
    boost = src[src.index("setInputVolume"):]
    assert "catch" in boost


def test_the_bridge_boost_cannot_break_a_call():
    """It runs after the session resolves and must never reject: a hosted app
    whose SDK build has no setInputVolume still has to connect."""
    src = _src(WEB / "apps" / "_bridge.js")
    assert "typeof" in src and "setInputVolume" in src


@pytest.mark.parametrize("path", [WEB / "call-widget.js", WEB / "showcase-call.js"],
                         ids=lambda p: p.stem)
def test_the_non_hosted_surfaces_boost_their_own_input_volume(path):
    """These two do not load _bridge.js -- they are the shell, not an iframe --
    so each carries the boost itself."""
    src = _src(path)
    assert "setInputVolume" in src, f"{path} never boosts input volume"
    assert "125" in src
