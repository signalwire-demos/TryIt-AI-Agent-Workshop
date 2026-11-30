"""The shell's experience views need the same side gutter the standalone pages get.

Every experience partial is rendered in two places:

  standalone   concierge.html -> <div class="container">{% include partial %}</div>
               .container { max-width: 1120px; margin: 0 auto; padding: 0 1.5rem }

  in the shell shell.html -> <main id="demo-mount" class="shell-main">{% include %}</main>
               .shell-main { position: relative; overflow-x: clip; min-width: 0 }

The shell version had no horizontal padding, so in the shell every view sat
flush against both viewport edges. Measured on the concierge view at 1600px
before the fix:

    .demo-main   left gap 0px
    .demo-side   right gap 0px
    h1           left gap 0px      <- the "M" of "Meet your guide" touched the edge

The right-hand side merely LOOKED inset because `.console` carries its own
1.75rem of internal padding. The left column has no such card, so its heading,
body copy, feature cards and callout all started at x=0.

The gutter belongs on `.shell-main` rather than on each partial, because all six
partials (concierge, assistant, assistant_live, sidecar, veronica, overview)
share that one mount point, and they must not each grow their own value.

1.5rem is not a new number: it is what `.container` already gives the same
markup on the standalone pages, so the two renderings now agree.
"""
import pathlib
import re

import pytest

_CSS = (pathlib.Path(__file__).resolve().parent.parent / "web" / "styles.css").read_text()
_SHELL = (pathlib.Path(__file__).resolve().parent.parent / "templates" / "shell.html").read_text()
_PARTIALS = sorted(
    (pathlib.Path(__file__).resolve().parent.parent / "templates" / "partials").glob("*_content.html"))


def _rule_body(selector: str) -> str:
    """The declaration block for a top-of-line selector, e.g. '.shell-main'."""
    m = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", _CSS)
    assert m, f"{selector} rule not found in styles.css"
    return m.group(1)


def _horizontal_padding(body: str) -> str | None:
    """The effective horizontal padding declared in a rule body, if any."""
    for prop in ("padding-inline", "padding-left", "padding"):
        m = re.search(re.escape(prop) + r"\s*:\s*([^;]+)", body)
        if m:
            return m.group(1).strip()
    return None


def test_shell_main_has_a_side_gutter():
    pad = _horizontal_padding(_rule_body(".shell-main"))
    assert pad is not None, (
        ".shell-main declares no horizontal padding, so every experience in the "
        "shell sits flush against both viewport edges")
    assert not re.fullmatch(r"0(px|rem|em|%)?", pad), \
        f".shell-main horizontal padding is {pad!r}, which is still flush"


def test_shell_gutter_matches_the_standalone_container():
    """Same markup in two places should not be inset by two different amounts."""
    shell_pad = _horizontal_padding(_rule_body(".shell-main"))
    assert shell_pad, ".shell-main declares no horizontal padding at all"
    container_pad = _horizontal_padding(_rule_body(".container"))
    assert container_pad, ".container lost its padding; the house value is gone"
    # .container is shorthand "0 1.5rem" -> take the inline component.
    parts = container_pad.split()
    expected = parts[1] if len(parts) >= 2 else parts[0]
    assert expected in shell_pad, (
        f".shell-main uses {shell_pad!r} but the standalone .container uses "
        f"{expected!r}; the same view would be inset differently in each place")


def test_every_partial_still_shares_the_one_mount():
    """The gutter is on .shell-main, which only works while that stays true.

    If a partial is ever mounted somewhere else, it loses the gutter silently,
    so this pins the assumption rather than leaving it implicit.
    """
    assert 'class="shell-main"' in _SHELL, "shell.html no longer mounts .shell-main"
    assert _PARTIALS, "no experience partials found"
    for p in _PARTIALS:
        first = p.read_text().lstrip().splitlines()[0]
        assert 'class="demo-view"' in first, (
            f"{p.name} no longer opens with .demo-view, so shell layout "
            "assumptions about it may not hold")


@pytest.mark.parametrize("partial", _PARTIALS, ids=lambda p: p.name)
def test_partials_do_not_add_their_own_side_padding(partial):
    """Guards against the fix being duplicated per view, which would double-inset
    the standalone pages (where .container already pads)."""
    first = partial.read_text().lstrip().splitlines()[0]
    assert not re.search(r"padding(-inline|-left)?\s*:", first), (
        f"{partial.name} sets padding on its root .demo-view; the gutter belongs "
        "on .shell-main so the standalone .container is not double-padded")
