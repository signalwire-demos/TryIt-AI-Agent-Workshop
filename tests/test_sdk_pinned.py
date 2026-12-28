"""Every page loads the same, pinned browser SDK: the one in docs/browser_sdk.json.

An unpinned https://cdn.signalwire.com/@signalwire/js resolves to whatever is
newest, which can be a release candidate whose surface differs from what the
code was written against, so prod behaviour would change with no deploy and no
way to tell which build a bug report came from. Two surfaces on different
builds is worse than either. So: one package, one version, one integrity hash,
recorded in docs/browser_sdk.json and matched everywhere.

scripts/cdn_drift.py --update moves every page and the record together. It
also sets `live_verified` to null, because a passing suite is not a live call:
the rc line's media and mute paths have only ever been proven on real calls.
"""
import json
import pathlib
import re

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_RECORD = json.loads((_ROOT / "docs" / "browser_sdk.json").read_text())
_TARGETS = sorted({*_ROOT.glob("templates/*.html"), *_ROOT.glob("web/**/*.html"),
                   *_ROOT.glob("web/*.js")})

# The bare package URL with no @version suffix, and any pinned one.
_UNPINNED = re.compile(r"cdn\.signalwire\.com/@signalwire/js(?![@\w.-])")
_PINNED = re.compile(r"cdn\.signalwire\.com/@signalwire/js@(\d+\.\d+\.\d+[\w.-]*)")
# The retired build the hosted apps used to load.
_OLD_CLIENT = re.compile(r"cdn\.signalwire\.com/@signalwire/client")


def _refs():
    for p in _TARGETS:
        text = p.read_text()
        yield p, text


def test_no_floating_sdk_reference():
    offenders = [f"{p.relative_to(_ROOT)}:{n}: {line.strip()[:100]}"
                 for p, text in _refs()
                 for n, line in enumerate(text.splitlines(), 1) if _UNPINNED.search(line)]
    assert not offenders, "unpinned @signalwire/js reference:\n" + "\n".join(offenders)


def test_no_page_loads_the_retired_client_build():
    offenders = [str(p.relative_to(_ROOT)) for p, text in _refs() if _OLD_CLIENT.search(text)]
    assert not offenders, f"still loading @signalwire/client: {offenders}"


def test_every_reference_is_the_recorded_version():
    found = {}
    for p, text in _refs():
        for m in _PINNED.finditer(text):
            found.setdefault(m.group(1), set()).add(str(p.relative_to(_ROOT)))
    assert set(found) == {_RECORD["version"]}, f"pinned versions: {found}"


def test_every_reference_carries_the_recorded_hash():
    """Each file that names the SDK URL also names the recorded hash."""
    missing = [str(p.relative_to(_ROOT)) for p, text in _refs()
               if _RECORD["url"] in text and _RECORD["integrity"] not in text]
    assert not missing, f"SDK URL without the recorded integrity hash: {missing}"


def test_record_is_self_consistent():
    assert _RECORD["package"] == "@signalwire/js"
    assert f"@signalwire/js@{_RECORD['version']}/" in _RECORD["url"]
    assert re.fullmatch(r"sha384-[A-Za-z0-9+/=]{64}", _RECORD["integrity"])
