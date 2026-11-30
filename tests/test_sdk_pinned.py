"""The browser SDK must be pinned.

An unpinned https://cdn.signalwire.com/@signalwire/js resolves to whatever is
newest, which can be a release candidate such as 4.0.0-rc.2 (confirmed from a
live call, `sdk: "4.0.0-rc.2"`). Its surface differs from what this code was
written against: `updateMicrophone`, `remoteStream$` and `localStream$` have
zero occurrences in that bundle, so switchMic's preferred path and the widget's
late-remote-stream branch are both dead code on it.

Floating means prod behaviour changes with no deploy and no way to tell which
build a bug report came from. cinebot pins @4.0.0-rc.0 for the same reason.
"""
import pathlib
import re

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_TARGETS = [
    _ROOT / "templates" / "workshop.html",
    _ROOT / "web" / "call-widget.js",
    _ROOT / "web" / "showcase-call.js",
]

# Matches the bare package URL with no @version suffix after "js".
_UNPINNED = re.compile(r"cdn\.signalwire\.com/@signalwire/js(?![@\w.-])")
_PINNED = re.compile(r"cdn\.signalwire\.com/@signalwire/js@(\d+\.\d+\.\d+[\w.-]*)")


def test_no_floating_sdk_reference():
    offenders = []
    for p in _TARGETS:
        if not p.exists():
            continue
        for n, line in enumerate(p.read_text().splitlines(), 1):
            if _UNPINNED.search(line):
                offenders.append(f"{p.name}:{n}: {line.strip()[:100]}")
    assert not offenders, "unpinned @signalwire/js reference:\n" + "\n".join(offenders)


def test_every_reference_pins_the_same_version():
    """Two surfaces loading different builds is worse than either choice."""
    found = {}
    for p in _TARGETS:
        if not p.exists():
            continue
        for m in _PINNED.finditer(p.read_text()):
            found.setdefault(m.group(1), []).append(p.name)
    assert len(found) <= 1, f"mixed pinned SDK versions: {found}"


def test_the_pin_is_the_version_that_was_actually_tested():
    """4.0.0-rc.2 is what prod was serving and what the remote-video and mute
    fixes were verified against on a live call. Changing it needs a fresh
    round of live verification, not just a passing test suite.
    """
    versions = set()
    for p in _TARGETS:
        if p.exists():
            versions.update(m.group(1) for m in _PINNED.finditer(p.read_text()))
    assert versions == {"4.0.0-rc.2"}, (
        f"expected the verified pin 4.0.0-rc.2, found {versions or 'none'}")
