"""What the state-flow chart DRAWS, rendered headlessly through node.

Two guarantees:

1. The routes the agent could have taken but didn't are drawn, not hidden
   behind a "Show routes not taken" button. The whole point of the chart in a
   workshop is contrasting the path taken against the paths available, so the
   contrast cannot be one click away -- and a capture of the modal never
   shows what is behind a button.

2. A node never reads as a failure when the function executed. Nothing in the
   renderer emits a failure state, but a tool's OWN returned text ("I'm
   unable to provide the current date and time...") printed bare under the
   function name looks like the chart's verdict. So every line is labelled:
   a node says what it was called with, what it returned, and that it ran.

These assert on rendered output rather than on source text, because "the
string 'ghost' appears in the file" can be true while the edges are hidden
behind a button.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RENDERER = ROOT / "web" / "workshop" / "state-flow.js"
HARNESS = Path(__file__).resolve().parent / "harness" / "render_state_flow.js"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None,
    reason="headless render needs node; the deploy target does not have it")


def _render(payload, tmp_path):
    """The HTML state-flow.js writes for `payload`, via the node harness."""
    f = tmp_path / "payload.json"
    f.write_text(json.dumps(payload))
    out = subprocess.run(
        ["node", str(HARNESS), str(RENDERER), str(f)],
        capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return out.stdout


# A finale call: one step, no transitions, one vision call that ran for
# 1.8s and came back with a refusal-shaped answer.
def _payload():
    return {
        "state_flow": {
            "initial_step": "greeting",
            "transitions": [],
            "gathers": [],
            "function_calls": [{
                "function": "get_visual_input",
                "step": "greeting",
                "duration_ms": 1800,
                "arguments": {"question": "What is the current date and time?"},
                "result": "I'm unable to provide the current date and time.",
            }],
            "session_end": None,
            "stats": {"transitions": 0, "unique_steps": 1, "tool_calls": 1,
                      "ai_initiated": 0, "forced": 0, "gather_questions": 0},
        },
        "agent_graph": {
            "initial_step": "greeting",
            "steps": [
                {"name": "greeting", "valid_steps": ["vision", "wrap_up"]},
                {"name": "vision", "valid_steps": ["wrap_up"]},
                {"name": "wrap_up", "valid_steps": []},
            ],
        },
    }


@pytest.fixture(scope="module")
def html(tmp_path_factory):
    return _render(_payload(), tmp_path_factory.mktemp("sf"))


# -- 1. routes not taken are the default view, not a click ---------------------

def test_no_toggle_button_is_rendered(html):
    assert "sf-toggle" not in html
    assert "routes not taken" not in html.lower().replace("route not taken", "")


def test_steps_never_visited_are_drawn_as_ghosts(html):
    """`vision` and `wrap_up` were defined but never entered: both must appear."""
    assert "vision" in html and "wrap_up" in html
    assert "class N" in html and "ghost;" in html


def test_the_legend_explains_the_ghosts_without_being_asked(html):
    assert "Route not taken" in html


def test_ghost_edges_are_dimmed_and_the_real_ones_are_not(html):
    """A route-not-taken edge and a step-called-this-tool edge are both dotted.
    With the ghosts always on screen, only linkStyle tells them apart -- and
    mermaid indexes links by order of appearance, so an off-by-one here dims
    the wrong edge instead of erroring."""
    code = html[html.index('<div class="mermaid">'):]
    order = [ln.strip() for ln in code.split("\n")
             if "-->" in ln or "-.->" in ln]
    style = [ln for ln in code.split("\n") if "linkStyle" in ln]
    assert len(style) == 1, style
    dimmed = {int(i) for i in
              style[0].split("linkStyle")[1].split()[0].split(",")}
    # index 0 is greeting -.-> get_visual_input: a call that really happened
    assert 0 not in dimmed
    assert "get_visual_input" not in "".join(order[i] for i in sorted(dimmed))
    assert len(dimmed) == len(order) - 1


def test_a_call_with_no_agent_graph_still_renders(tmp_path):
    """The graph endpoint is best-effort and can come back empty."""
    p = _payload()
    p["agent_graph"] = {"initial_step": None, "steps": []}
    out = _render(p, tmp_path)
    assert "get_visual_input" in out
    assert "Route not taken" not in out       # nothing to explain
    assert "ghost;" not in out


# -- 2. a function node attributes its own text --------------------------------

def test_the_result_line_says_it_is_what_the_function_returned(html):
    """Unlabelled, this text reads as the chart declaring a failure."""
    assert "returned: I'm unable to provide" in html


def test_the_argument_line_is_labelled_too(html):
    assert "args: What is the current date" in html


def test_the_duration_says_the_function_ran(html):
    """1.8s alone is a number; 'ran in 1.8s' is evidence it executed."""
    assert "ran in 1.8s" in html


def test_node_label_lines_stay_under_the_mermaid_wrapping_width(html):
    """wrappingWidth is 260px (workshop.html); a line over ~36 characters is
    clipped rather than wrapped, which is the bug that produced 'greetir'."""
    start = html.index("get_visual_input")
    label = html[start:html.index('"]', start)]
    for line in label.split("<br/>"):
        assert len(line) <= 36, line
