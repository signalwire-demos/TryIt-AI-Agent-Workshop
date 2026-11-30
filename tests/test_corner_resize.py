"""Both log panels resize from the TOP-LEFT grip, not the bottom-right.

Both the workshop's Event Log and the shell's Tools drawer are `position:
fixed` docked to the viewport's bottom-right. CSS `resize` only ever puts its
grip at the bottom-right corner, which for a panel pinned there cannot move --
dragging it grew the box AWAY from the cursor. The old workaround re-anchored
each panel by top/left on open purely to make that grip track the drag, which
un-docked the panel and needed stale-coordinate handling on reopen.

Gripping the top-left instead means right/bottom stay pinned and growing the
box moves the top-left corner toward the cursor. These tests pin that, and
pin the two layout consequences that are easy to regress: `hidden` must still
hide a now-flex drawer, and the grip must not scroll away with the entries.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


@pytest.fixture(scope="module")
def module_js():
    return (WEB / "corner-resize.js").read_text()


@pytest.fixture(scope="module")
def styles():
    return (WEB / "styles.css").read_text()


@pytest.fixture(scope="module")
def workshop():
    return (ROOT / "templates" / "workshop.html").read_text()


@pytest.fixture(scope="module")
def shell_js():
    return (WEB / "shell.js").read_text()


# -- the grip -------------------------------------------------------------

def test_module_is_served(client):
    assert client.get("/static/corner-resize.js").status_code == 200


def test_drag_up_and_left_grows_the_panel(module_js):
    """The whole point: the delta is start-minus-current, so moving the
    pointer up/left increases the size."""
    assert "startW + (startX - e.clientX)" in module_js
    assert "startH + (startY - e.clientY)" in module_js


def test_grip_sits_in_the_top_left_corner(styles, workshop):
    for css in (styles, workshop):
        assert ".corner-grip" in css
    assert "cursor:nwse-resize" in styles or "cursor: nwse-resize" in styles


def test_drag_survives_leaving_the_small_grip(module_js):
    assert "setPointerCapture" in module_js
    assert "releasePointerCapture" in module_js


def test_grip_is_keyboard_resizable(module_js):
    """CSS `resize` never was. The grip is a real <button>."""
    assert 'grip.type = "button"' in module_js
    assert "ArrowLeft" in module_js and "ArrowUp" in module_js
    assert "aria-label" in module_js


def test_sizing_limits_come_from_css_not_duplicated_in_js(module_js):
    """min/max live in the stylesheets; the module reads computed style so
    there is one source of truth."""
    assert "getComputedStyle" in module_js
    assert "cs.minWidth" in module_js and "cs.maxHeight" in module_js


# -- zoom correctness (found in the browser, not by static analysis) ------

def test_drag_math_uses_css_pixels_not_rendered_pixels(module_js):
    """getBoundingClientRect() returns RENDERED px; style.width writes CSS px.
    body[data-page="workshop"] carries `zoom: 0.8`, so they differ by 1.25x.
    Measured live: a 90px drag grew the panel 41px before this was fixed."""
    assert "startW = box.offsetWidth" in module_js
    assert "startH = box.offsetHeight" in module_js
    assert "box.getBoundingClientRect().width" not in module_js.split("function scaleOf")[0]


def test_pointer_delta_is_converted_to_css_pixels(module_js):
    assert "function scaleOf" in module_js
    assert "/ startScale" in module_js


def test_keyboard_resize_also_uses_css_pixels(module_js):
    body = module_js[module_js.index('grip.addEventListener("keydown"'):]
    assert "box.offsetWidth + dw" in body


def test_only_px_limits_are_trusted(module_js):
    """Computed min/max can be `90vw` or `none`; parseFloat("90vw") is 90, a
    nonsense 90px cap that pins the panel at its minimum."""
    assert "slice(-2) !== 'px'" in module_js


def test_a_bad_max_can_never_beat_the_min(module_js):
    assert "if (hi < lo) hi = lo;" in module_js


def test_viewport_caps_are_converted_out_of_rendered_pixels(module_js):
    body = module_js[module_js.index("function limits"):]
    body = body[:body.index("\n  }")]
    assert "/ scale" in body


# -- layout prerequisites the drag depends on ----------------------------

def test_the_workshop_grip_resolves_against_the_panel_itself(workshop):
    """The grip is position: absolute. On the workshop .api-log is position:
    static inside a fixed stack, and only landed right by accident --
    backdrop-filter made it a containing block. Made explicit so removing the
    blur cannot move the grip to .bottom-right-stack."""
    expanded = workshop[workshop.index(".api-log:not(.is-collapsed)"):]
    expanded = expanded[:expanded.index("}")]
    assert "position: relative" in expanded


def test_the_shell_drawer_stays_fixed_and_docked(styles):
    """Regression guard, caught live: appending `position: relative` to this
    block to "harden" the containing block OVERRODE its position: fixed and
    un-docked the drawer -- left: -16, bottom past the viewport, and the docked
    corner moved with the drag. `fixed` is already a containing block."""
    drawer = styles[styles.index(".tools-drawer{"):]
    drawer = drawer[:drawer.index("}")]
    assert "position:fixed" in drawer
    assert "position:relative" not in drawer
    assert "right:16px" in drawer and "bottom:84px" in drawer


def test_the_workshop_panel_is_not_shrunk_by_its_flex_parent(workshop):
    """.bottom-right-stack is a flex container, so the panel is a flex ITEM;
    flex-shrink pulled a dragged size back to the container's."""
    expanded = workshop[workshop.index(".api-log:not(.is-collapsed)"):]
    expanded = expanded[:expanded.index("}")]
    assert "flex: none" in expanded


def test_panel_can_never_outgrow_the_viewport(module_js):
    assert "global.innerWidth" in module_js and "global.innerHeight" in module_js


# -- neither panel uses CSS resize any more ------------------------------

def test_css_resize_is_gone_from_both_panels(styles, workshop):
    assert "resize:both" not in styles
    assert "resize: both" not in workshop


def test_neither_panel_re_anchors_itself_any_more(shell_js, workshop):
    """The stale-coordinate class of bug is removed, not worked around."""
    for src in (shell_js, workshop):
        assert "AnchorTopLeft" not in src
        assert "anchorTopLeft" not in src


# -- layout consequences of making the drawer a flex column -------------

def test_hidden_still_hides_the_flex_drawer(styles):
    """display:flex on .tools-drawer would otherwise defeat the `hidden`
    attribute the toggle relies on."""
    assert ".tools-drawer[hidden]{display:none}" in styles


def test_only_the_feed_scrolls_so_the_grip_stays_put(styles):
    """An absolutely-positioned grip inside an `overflow:auto` box scrolls
    away with the content."""
    assert ".tools-drawer .console-feed{flex:1;min-height:0;overflow-y:auto}" in styles
    drawer = styles[styles.index(".tools-drawer{"):]
    drawer = drawer[:drawer.index("}")]
    assert "overflow:hidden" in drawer


# -- both surfaces load it and wire persistence -------------------------

def test_both_surfaces_load_the_module(workshop):
    assert "/static/corner-resize.js" in workshop
    shell_html = (ROOT / "templates" / "shell.html").read_text()
    assert "/static/corner-resize.js" in shell_html


def test_size_persists_only_when_a_drag_finishes(workshop, shell_js):
    assert "onEnd: persistSize" in workshop
    assert "onEnd: drawerPersistSize" in shell_js
