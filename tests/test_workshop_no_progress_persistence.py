"""The workshop must start at the beginning on every refresh.

Progress is deliberately NOT persisted. Hydrating these four keys out of
localStorage would make a returning browser skip the landing entirely and
resume at whichever version it was last on:

    sdkworkshop.onboardingComplete   -> skipped the landing
    sdkworkshop.milestone            -> kept unlocked versions unlocked
    sdkworkshop.visited              -> kept the "visited" pips lit
    sdkworkshop.activeStep           -> reopened the last version

plus `sdkworkshop.receipts`, whose souvenirs are numbered and capped at 50, so a
"fresh" start would show receipt #17 from somebody else's session.

This matters most on a shared machine: the workshop runs at events, where the
next attendee inherits the previous one's browser. The same reasoning already
applied to `verifiedNumber`, which was never hydrated because a persisted value
would pre-fill the dial code with the last attendee's phone number.

Two levels of check, because a source-grep alone would pass against code that
reads the keys through a computed string:

  * behavioural -- run the real state initialiser under a localStorage spy and
    assert it reads nothing and that persist() writes nothing
  * invariant   -- assert no progress key is read back anywhere in the template

Display preferences (the tools-drawer size, the receipts panel's collapsed
flag) are NOT progress and are intentionally still persisted.
"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

_WORKSHOP_HTML = (pathlib.Path(__file__).resolve().parent.parent
                  / "templates" / "workshop.html").read_text()

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="needs node to execute the state initialiser")

# Every key that encodes "where the attendee got to".
_PROGRESS_KEYS = [
    "sdkworkshop.onboardingComplete",
    "sdkworkshop.milestone",
    "sdkworkshop.visited",
    "sdkworkshop.activeStep",
    "sdkworkshop.verifiedNumber",
    "sdkworkshop.receipts",
]


def _brace_match(start: int) -> str:
    """Source from `start` through the brace-balanced block that follows it."""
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
    raise AssertionError("unbalanced braces")


def _state_block() -> str:
    """PROGRESS_KEYS + purgeProgress() + its boot call + the state literal.

    Extracted as one contiguous region because the purge runs before the state
    is built, and the test asserts on both.
    """
    start = _WORKSHOP_HTML.find("const PROGRESS_KEYS = [")
    assert start != -1, "PROGRESS_KEYS not found in workshop.html"
    state_at = _WORKSHOP_HTML.find("const state = {", start)
    assert state_at != -1, "const state = { not found after PROGRESS_KEYS"
    end = state_at + len(_brace_match(state_at))
    return _WORKSHOP_HTML[start:end] + ";"


def _persist_fn() -> str:
    start = _WORKSHOP_HTML.find("function persist()")
    assert start != -1, "function persist() not found in workshop.html"
    return _brace_match(start)


_HARNESS = """
// localStorage spy: records every access so the test can assert on reads too,
// not just on the resulting state.
const reads = [], writes = [], removes = [];
const store = {
  // Pre-seed exactly what a returning attendee's browser would hold. If the
  // initialiser reads any of it, the assertions below catch it.
  "sdkworkshop.onboardingComplete": "1",
  "sdkworkshop.milestone": "3",
  "sdkworkshop.visited": JSON.stringify(["/hello", "/tool", "/skills"]),
  "sdkworkshop.activeStep": "/skills",
  "sdkworkshop.verifiedNumber": "+15551234567",
};
globalThis.localStorage = {
  getItem(k) { reads.push(k); return k in store ? store[k] : null; },
  setItem(k, v) { writes.push(k); store[k] = String(v); },
  removeItem(k) { removes.push(k); delete store[k]; },
};

const STEPS_META = [
  { route: "/hello" }, { route: "/tool" }, { route: "/skills" }, { route: "/complete" },
];

STATE_BLOCK

// Snapshot what the page opens with, BEFORE simulating any navigation below.
const boot = {
  onboardingComplete: state.onboardingComplete,
  milestone: state.milestone,
  visitedCount: Array.isArray(state.visited) ? state.visited.length : "not-an-array",
  activeStep: state.activeStep,
};
const readsAtBoot = reads.slice();

PERSIST_FN

// A change mid-workshop must not leave anything behind either.
state.onboardingComplete = true;
state.milestone = 3;
state.visited = ["/hello", "/tool"];
state.activeStep = "/skills";
persist();

console.log(JSON.stringify({ reads, readsAtBoot, writes, removes, start: boot }));
"""


def _run() -> dict:
    harness = (_HARNESS
               .replace("STATE_BLOCK", _state_block())
               .replace("PERSIST_FN", _persist_fn()))
    proc = subprocess.run(["node", "-e", harness],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_state_does_not_hydrate_progress_from_storage():
    out = _run()
    leaked = [k for k in out["reads"] if k in _PROGRESS_KEYS]
    assert leaked == [], (
        f"the state initialiser read persisted progress: {leaked}. A returning "
        "browser would resume instead of starting at the beginning")


def test_state_starts_at_the_beginning():
    """Even with a fully-populated store, the workshop opens on the landing."""
    out = _run()
    assert out["start"]["onboardingComplete"] is False, (
        "onboardingComplete is true on boot, so the landing is skipped")
    assert out["start"]["milestone"] == 1
    assert out["start"]["visitedCount"] == 0
    assert out["start"]["activeStep"] == "/hello", (
        "the first version must be active on every refresh")


def test_persist_writes_no_progress():
    out = _run()
    written = [k for k in out["writes"] if k in _PROGRESS_KEYS]
    assert written == [], (
        f"persist() still stores progress: {written}. Nothing under the "
        "sdkworkshop progress namespace may be written")


def test_stale_progress_is_purged_on_boot():
    """Not reading is not enough: leaving one attendee's progress sitting in a
    shared browser is the same data at rest that verifiedNumber is purged for."""
    out = _run()
    for key in _PROGRESS_KEYS:
        assert key in out["removes"], f"{key} is left behind in localStorage on boot"


@pytest.mark.parametrize("key", _PROGRESS_KEYS)
def test_no_progress_key_is_read_back_by_literal(key):
    """Catches a re-introduction through any other code path in the template.

    Only catches literal `getItem("sdkworkshop.x")`. The receipts module reads
    through a `KEY` variable, which this cannot see -- hence the dedicated test
    below. Kept because a literal is how it would most likely come back.
    """
    pattern = re.compile(r"getItem\(\s*[\"']" + re.escape(key))
    hits = [n for n, line in enumerate(_WORKSHOP_HTML.splitlines(), 1)
            if pattern.search(line)]
    assert hits == [], f"{key} is read back at workshop.html:{hits}"


def _receipts_module() -> str:
    """The receipts IIFE, which reads storage via a variable, not a literal."""
    start = _WORKSHOP_HTML.find("const receipts = (() => {")
    assert start != -1, "receipts module not found in workshop.html"
    return _brace_match(start)


def test_receipts_do_not_survive_a_refresh():
    """Souvenirs are numbered and capped at 50.

    Hydrating them meant a "fresh" visit could open showing receipt #17 minted
    by whoever used the browser before. The grep test above cannot see this,
    because the module reads `localStorage.getItem(KEY)`.
    """
    src = _receipts_module()
    assert "getItem" not in src, (
        "the receipts module still hydrates from localStorage, so a refresh "
        "would inherit the previous visitor's souvenirs")
    assert "setItem(KEY," not in src.replace(" ", ""), (
        "the receipts list is still written to localStorage")


def test_receipts_start_empty_and_numbered_from_one():
    src = _receipts_module()
    assert re.search(r"let\s+list\s*=\s*\[\]\s*;", src), \
        "receipts list must start empty"
    assert re.search(r"let\s+nextNum\s*=\s*1\s*;", src), \
        "receipt numbering must restart at 1 each visit"


def test_display_preferences_are_still_persisted():
    """The ask was about progress. How the page LOOKS should still stick, so
    this pins the line: a future cleanup must not sweep these away too."""
    assert re.search(r"setItem\(\s*SIZE_KEY", _WORKSHOP_HTML), \
        "the tools drawer size is a display preference and should still persist"
    assert 'setItem(KEY + ".collapsed"' in _WORKSHOP_HTML, \
        "the receipts panel collapsed flag should still persist"
