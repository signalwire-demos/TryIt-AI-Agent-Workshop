"""A quiet coach must not look like a dead one.

One connected call can produce 12 frames like these:

    start 1  turn 2  request 2  tool_call 1  skip 1  tool_result 1
    utterance 1  stop 1  final 1  conversation_summary 1   -- insight 0

If handleFrame() renders only the utterance, everything else falls through,
including `conversation_summary`, which carries real content. With no insight
and nothing else drawn, the panel sits on its pre-connect placeholder for the
entire call and is indistinguishable from a broken feed.

A coach that emits `sidecar_skip` with reason "call has just begun" is
behaving correctly; its own prompt permits it. So the answer is not to force
insights, it is to make discretion visible.

The frame literals below are the real ones off the wire, not invented shapes.
"""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_APP_JS = (_ROOT / "web" / "sidecar" / "app.js").read_text()
_PARTIAL = (_ROOT / "templates" / "partials" / "sidecar_content.html").read_text()
_CSS = (_ROOT / "web" / "styles.css").read_text()

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="needs node to execute the panel JS")


def _js_function(name: str) -> str:
    """Extract one JS function by brace matching.

    Skips string literals AND comments. The comment handling is not optional
    politeness: the extractor copied around this suite treats the apostrophe in
    a word like "coach's" as an opening quote, swallows the rest of the file
    looking for its partner, and returns 300 lines of garbage that node then
    rejects with a syntax error pointing nowhere near the real problem.
    """
    for opener in (f"async function {name}(", f"function {name}("):
        start = _APP_JS.find(opener)
        if start != -1:
            break
    else:
        raise AssertionError(f"{name} not found in web/sidecar/app.js")
    i = _APP_JS.index("{", start)
    depth, quote = 0, ""
    while i < len(_APP_JS):
        ch = _APP_JS[i]
        nxt = _APP_JS[i + 1:i + 2]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
        elif ch == "/" and nxt == "/":
            i = _APP_JS.find("\n", i)
            if i == -1:
                break
            continue
        elif ch == "/" and nxt == "*":
            end = _APP_JS.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            continue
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


def _context_tools_decl() -> str:
    """frameKind closes over the module-scope CONTEXT_TOOLS set; take the real
    declaration so the test cannot drift from the shipped tool list."""
    m = re.search(r"^const CONTEXT_TOOLS = .*?;$", _APP_JS, re.M)
    assert m, "CONTEXT_TOOLS declaration not found in web/sidecar/app.js"
    return m.group(0)


# Verbatim from a live call. Only `insight` is synthesised -- the coach
# emitted none on that call, which is the whole point.
CAPTURED = {
    "start": {"call_id": "c1", "type": "start", "ts": 1786050072985094},
    "turn": {"call_id": "c1", "type": "turn", "ts": 1786050072987090, "content": ""},
    "request": {"call_id": "c1", "type": "request", "ts": 1786050072988298},
    "tool_call": {"call_id": "c1", "type": "tool_call", "ts": 1786050074547476,
                  "name": "sidecar_skip", "args": '{"reason":"call has just begun"}'},
    "skip": {"call_id": "c1", "type": "skip", "ts": 1786050074547511},
    "tool_result": {"call_id": "c1", "type": "tool_result", "ts": 1786050074547518,
                    "content": '{"response":"ok"}', "name": "sidecar_skip"},
    "utterance": {"call_id": "c1", "type": "utterance",
                  "ts": "2026-08-06T21:01:16.834067+00:00",
                  "role": "local-caller", "content": "Jordan Mills speaking."},
    "stop": {"call_id": "c1", "type": "stop", "ts": 1786050130950890},
    "final": {"call_id": "c1", "type": "final", "ts": 1786050130951007},
    "conversation_summary": {"call_id": "c1", "type": "conversation_summary",
                             "ts": "2026-08-06T21:02:12.478818+00:00",
                             "content": "Jordan Mills introduced himself as the caller."},
    "insight": {"call_id": "c1", "type": "insight",
                "content": "Anchor on total cost of ownership, not seat cost."},
    # A skip announced itself as tool_call + skip + tool_result, so an insight
    # plausibly announces itself as a tool_call too. Never captured either way.
    "insight_as_tool_call": {"call_id": "c1", "type": "tool_call",
                             "name": "insight",
                             "args": '{"content":"Ask: how many seats?"}'},
    "context_tool_result": {"call_id": "c1", "type": "tool_result",
                            "name": "lookup_competitor",
                            "content": "ACME undercuts on seat price."},
}


def _kinds() -> dict:
    """Run frameKind() over every captured frame in node."""
    script = (_context_tools_decl() + "\n"
              + _js_function("frameKind") + "\n"
              + "const F = " + json.dumps(CAPTURED) + ";\n"
              + "const out = {};\n"
              + "for (const k in F) out[k] = frameKind(F[k]);\n"
              + "console.log(JSON.stringify(out));\n")
    proc = subprocess.run(["node", "-e", script], capture_output=True,
                          text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_the_summary_frame_is_no_longer_dropped():
    """It carried real content and rendered nowhere."""
    assert _kinds()["conversation_summary"] == "summary"


def test_a_skip_is_recognised_as_deliberate_silence():
    """The coach choosing not to speak is information, not absence of it."""
    assert _kinds()["skip"] == "skip"


def test_a_request_tick_marks_the_coach_as_alive():
    """`request` is the coach evaluating a turn. Two arrived during the capture
    while the panel showed nothing at all."""
    assert _kinds()["request"] == "tick"


def test_an_insight_still_wins_the_hero():
    assert _kinds()["insight"] == "insight"


def test_an_insight_announced_as_a_tool_call_is_not_missed():
    """The one frame shape never observed. Betting on a single shape is how the
    original defect stayed invisible for two sessions."""
    k = _kinds()
    assert k["insight_as_tool_call"] == "insight"
    # The coach's OTHER tool calls must not be mistaken for insights.
    assert k["tool_call"] == "bookkeeping"


def _insight_text(frame: dict) -> str:
    script = (_js_function("insightText") + "\n"
              + "console.log(JSON.stringify(insightText("
              + json.dumps(frame) + ")));\n")
    proc = subprocess.run(["node", "-e", script], capture_output=True,
                          text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_the_rep_line_is_read_from_content_or_from_json_args():
    assert _insight_text(CAPTURED["insight"]).startswith("Anchor on")
    assert _insight_text(CAPTURED["insight_as_tool_call"]) == "Ask: how many seats?"


def test_an_unparseable_frame_costs_one_line_not_the_panel():
    assert _insight_text({"type": "insight"}) == ""
    assert _insight_text({"type": "tool_call", "name": "insight",
                          "args": "{not json"}) == "{not json"


def test_an_utterance_still_reaches_the_transcript():
    """The one frame that already worked. It must keep working."""
    assert _kinds()["utterance"] == "utterance"


def test_named_context_tools_still_make_a_context_card():
    k = _kinds()
    assert k["context_tool_result"] == "context"
    # sidecar_skip's own tool_result is bookkeeping, not context to show.
    assert k["tool_result"] != "context"


def test_call_end_is_distinguishable_from_a_quiet_call():
    """`final`/`stop` must not read as 'still listening' forever."""
    k = _kinds()
    assert k["final"] == "ended"
    assert k["stop"] == "ended"


def test_every_captured_frame_type_is_classified():
    """No frame may fall through unnamed -- an unhandled type is how the whole
    defect stayed invisible."""
    unknown = [name for name, kind in _kinds().items() if kind == "unknown"]
    assert not unknown, f"frames still falling through: {unknown}"


# --- panel markup ---------------------------------------------------------

def test_the_hero_eyebrow_carries_a_live_state():
    """The eyebrow was the static string 'Coach says' whether the coach was
    idle, listening, or finished."""
    assert 'id="coach-state"' in _PARTIAL, (
        "no live state element on the coach hero")


def test_new_talking_points_are_announced_to_screen_readers():
    """The hero text swaps silently; without a live region a rep using a
    screen reader gets no cue at all."""
    m = re.search(r'<[^>]*class="[^"]*coach-hero-text[^"]*"[^>]*>', _PARTIAL)
    assert m and "aria-live" in m.group(0), (
        f"coach-hero-text is not a live region: {m.group(0) if m else 'missing'}")


def test_the_heartbeat_respects_reduced_motion():
    """A pulsing dot is motion. The file already honours this for coachFlash."""
    block = re.findall(r"@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{(.*?)\n\}",
                       _CSS, re.S)
    assert any("coach-dot" in b for b in block), (
        "the coach heartbeat keeps animating under prefers-reduced-motion")
