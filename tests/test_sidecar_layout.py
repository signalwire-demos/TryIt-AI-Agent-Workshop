"""The sidecar's columns must not crush each other.

Crushed columns show up as Insight History wrapping one word per line, Context
cards with the tool name overlapping the response text, a short transcript
reply rendered as a 52px sliver, and Playbook tool descriptions wrapped to
two words.

Most of that comes from one mistake: a grid keyed to a VIEWPORT media query
while the grid itself lives inside a much narrower container:

- `.call-grid` sits inside `.demo-main`, which loses width to a 380px fixed
  sidebar. Between a 1400px and an 820px viewport, `.demo-main` goes
  1000px -> 420px and `#coach-log` collapses 342px -> 110px, which is the
  one-word-per-line column, while a `min-width: 1024px` query still applies.
- `.console-tool-head` renders inside the 380px `.demo-side`, so a
  `max-width: 560px` query never fires on a desktop viewport and the
  `minmax(140px, max-content) 1fr` split stays squeezed into 380px.

A media query cannot see the container's width; a container query can. These
pin the container-query approach so the defect class cannot come back by
someone "fixing" it with another breakpoint.

The fourth was `.sidecar-context-card` inheriting a three-column reservation
grid while the sidecar appends only two children.

Verified live at 1440px after the fix: #coach-log 358px, tool description
291px, context name and body stacked (no overlap), short bubble 136px, and no
horizontal page scroll.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def styles():
    return (ROOT / "web" / "styles.css").read_text()


# -- the container-query fixes -------------------------------------------

def test_the_call_grid_split_is_keyed_to_its_container(styles):
    assert "container-name: demomain" in styles
    assert "@container demomain" in styles


def test_the_playbook_rows_are_keyed_to_their_container(styles):
    assert "container-name: demoside" in styles
    assert "@container demoside" in styles


def test_the_containers_actually_declare_containment(styles):
    """`@container` matches nothing unless the ancestor opts in with
    container-type."""
    for sel in (".demo-main {", ".demo-side {"):
        block = styles[styles.index(sel):]
        block = block[:block.index("}")]
        assert "container-type: inline-size" in block, f"{sel} is not a container"


def test_the_old_viewport_split_no_longer_wins_for_the_sidecar(styles):
    """The 1024px media rule still exists for other demos, so the sidecar's
    own copy has to be neutralised or it would beat the container query on
    specificity ordering."""
    block = styles[styles.index('.demo-view[data-demo="sidecar"] .call-grid {'):]
    block = block[:block.index("}")]
    assert "grid-template-columns: minmax(0, 1fr)" in block


def test_the_coach_column_has_a_floor(styles):
    """Even in two-column mode the coach side must not ratchet to a sliver."""
    block = styles[styles.index("@container demomain"):]
    block = block[:block.index("\n}")]
    assert "minmax(250px, 2fr)" in block


# -- the context card is no longer a reservation row --------------------

def test_context_cards_stack_instead_of_inheriting_the_reservation_grid(styles):
    """.bobbys-reservation-card is `76px 1fr auto`; the sidecar appends only a
    title and a fields block, so the tool name was crushed into the 76px track
    and spilled over the response text."""
    block = styles[styles.index(".sidecar-context-card {"):]
    block = block[:block.index("}")]
    assert "grid-template-columns: minmax(0, 1fr)" in block


def test_long_tool_output_can_break_anywhere(styles):
    """Tool responses are unbroken JSON-ish strings; without this they force
    the column wider than its track and overflow."""
    block = styles[styles.index(".sidecar-context-card .bobbys-reservation-party {"):]
    block = block[:block.index("}")]
    assert "overflow-wrap: anywhere" in block


# -- short transcript replies stay legible ------------------------------

def test_a_short_reply_is_not_a_sliver(styles):
    """"No." shrink-wrapped to 52px with the lane label stacked above it,
    rendering a tall narrow box. min() so it still cannot overflow a narrow
    container."""
    assert "#sidecar-transcript .replay-bubble { min-width: min(100%, 8.5rem); }" in styles


# -- the height clamp must not survive stacking -------------------------

def test_the_height_clamp_is_scoped_to_the_two_column_layout(styles):
    """The regression that made the page look broken. `.call-grid` carries
    `height: clamp(520px, ...)` for the two-column layout. When the grid
    stacked, two rows were squeezed into 520px, so the coach cards overflowed
    their row and spilled over the call controls. Stacked has to mean
    height: auto, and the clamp has to live inside the container query with the
    two-column split."""
    stacked = styles[styles.index('.demo-view[data-demo="sidecar"] .call-grid {'):]
    stacked = stacked[:stacked.index("}")]
    assert "height: auto" in stacked, "stacked sidecar grid keeps a fixed height"

    two_col = styles[styles.index("@container demomain (min-width:"):]
    two_col = two_col[:two_col.index("\n}")]
    assert "clamp(520px" in two_col, "the clamp is not scoped to the two-column case"


def test_the_two_column_threshold_is_not_over_eager(styles):
    """820px stacked far too early: the one-word-per-line column only appeared
    below roughly 500px of container, and stacking sooner left a full-width
    call stage that was mostly empty."""
    import re
    m = re.search(r"@container demomain \(min-width: (\d+)px\)", styles)
    assert m, "no min-width container query for demomain"
    assert int(m.group(1)) <= 650, f"threshold {m.group(1)}px stacks too eagerly"


def test_the_call_controls_keep_their_buttons_paired(styles):
    """In a narrow stage column the status label pushed Connect to the end of
    line one and dropped Hang up alone onto line two."""
    assert ".demo-view[data-demo=\"sidecar\"] .call-controls .status { flex: 1 0 100%; }" in styles
