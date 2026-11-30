"""A first-time visitor's very first dial must not dead-end.

Reproduced on prod in a clean browser profile: the first click after a session
is created fails with

    [Session] Error creating outbound call: [object TimeoutErrorImpl]
    -> status "Call create timeout"

and the peer connection ends `closed` with zero senders. Clicking again
connects immediately. The address is provisioned at token time, so the first
dial races the platform publishing it.

Retrying reuses nothing: the timed-out client's peer connection is already
closed (the console also logs "addTransceiver ... signalingState is 'closed'"),
so the retry has to run start() again for a fresh client, which is exactly what
the second human click did.
"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

_APP_JS = (pathlib.Path(__file__).resolve().parent.parent
           / "web" / "call-widget.js").read_text()

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="needs node to execute the widget JS")


def _js_function(name: str) -> str:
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
FUNCTIONS

// The real rejection had no useful name or message: it stringified as
// "[object TimeoutErrorImpl]". That shape must be recognised.
const timeoutImpl = { toString: () => '[object TimeoutErrorImpl]' };

const cases = {
  namedTimeout:   isTransientDialError({ name: 'TimeoutError', message: '' }),
  messageTimeout: isTransientDialError({ name: 'Error', message: 'Call create timeout' }),
  stringifyOnly:  isTransientDialError(timeoutImpl),
  permission:     isTransientDialError({ name: 'NotAllowedError', message: 'permission denied' }),
  generic:        isTransientDialError({ name: 'Error', message: 'boom' }),
  nullish:        isTransientDialError(null)
};
console.log(JSON.stringify(cases));
"""


def _run() -> dict:
    script = _HARNESS.replace("FUNCTIONS", _js_function("isTransientDialError"))
    proc = subprocess.run(["node", "-e", script],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_recognises_the_error_shape_prod_actually_threw():
    """It carried no useful name or message, only a toString."""
    assert _run()["stringifyOnly"] is True


def test_recognises_named_and_message_timeouts():
    out = _run()
    assert out["namedTimeout"] is True
    assert out["messageTimeout"] is True


def test_does_not_retry_a_permission_denial():
    """Retrying a denied microphone just shows the same dialog again."""
    assert _run()["permission"] is False


def test_does_not_retry_unknown_failures():
    out = _run()
    assert out["generic"] is False
    assert out["nullish"] is False


def test_retry_happens_once_and_creates_a_fresh_attempt():
    """Reusing the timed-out client is not viable, and an unbounded retry would
    hammer the platform on a genuine outage."""
    src = _js_function("start")
    assert "isTransientDialError" in src, "start() never checks for a transient dial failure"
    assert "dialRetried" in src, "no once-only guard on the retry"
    # The retry must re-enter start(), not re-dial the dead client.
    retry_block = src[src.index("isTransientDialError"):]
    assert re.search(r"start\s*\(\s*state\s*\)", retry_block), (
        "the retry must call start() again for a fresh client")


def test_retry_guard_resets_so_a_later_call_can_also_retry():
    stop_src = _js_function("stop")
    assert "dialRetried" in stop_src, (
        "dialRetried is never reset, so only the first call of a page load "
        "would ever get a retry")
