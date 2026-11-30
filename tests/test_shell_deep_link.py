"""A deep link must not paint the overview before mounting the target demo.

shell.html always server-renders partials/overview_content.html into
#demo-mount, because a URL fragment never reaches the server: /experiences
plus "#/ginos" arrives as a request for /experiences with no way to know the
target. shell.js can only resolve the hash after the document has parsed, so
without help the overview paints first and is swapped a moment later. That
reads as "the showcase flashes up before my app".

The fix hides the stale mount before first paint when the hash names another
view, and shell.js reveals it once it has mounted the right one. These tests
pin all three halves: the marker, the CSS that acts on it, and the reveal
(without which a deep link would leave a permanently blank page).
"""
import pathlib
import re

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_SHELL_HTML = (_ROOT / "templates" / "shell.html").read_text()
_SHELL_JS = (_ROOT / "web" / "shell.js").read_text()

_MARKER = "deep-link-pending"


def test_marker_is_set_before_the_mount_is_parsed():
    """The class has to land on <html> ahead of #demo-mount, or the overview
    gets a chance to paint unhidden."""
    assert _MARKER in _SHELL_HTML, "no pre-paint deep-link marker in shell.html"
    marker_at = _SHELL_HTML.index(_MARKER)
    mount_at = _SHELL_HTML.index('id="demo-mount"')
    assert marker_at < mount_at, (
        "the deep-link marker must be set before #demo-mount is parsed")


def test_marker_is_keyed_on_a_real_deep_link():
    """A bare '#', an empty hash, or '#/' is the overview, which must stay
    visible; only '#/<something>' is a deep link."""
    # Anchor on the statement that adds the class, not on the CSS rule that
    # merely mentions the same name.
    add_at = _SHELL_HTML.index(f"classList.add('{_MARKER}')")
    guard = _SHELL_HTML[:add_at]
    guard = guard[guard.rindex("<script>"):]
    assert "location.hash" in guard, "the marker is not keyed on the hash"
    # Must require at least one character after '#/', so '#/' alone is not a
    # deep link and the overview stays visible.
    assert "slice(2)" in guard or re.search(r"#\\?/\.\+", guard), (
        "marker should only apply when the hash names a view")


def test_css_hides_the_mount_while_pending():
    assert re.search(rf"\.{_MARKER}[^{{]*#demo-mount[^{{]*{{[^}}]*"
                     r"(visibility\s*:\s*hidden|display\s*:\s*none)",
                     _SHELL_HTML), "no rule hiding #demo-mount while pending"


def test_shell_js_reveals_the_mount_again():
    """Without a reveal the page stays blank forever on a deep link, which is
    strictly worse than the flash it replaces."""
    assert _MARKER in _SHELL_JS, "shell.js never clears the deep-link marker"
    assert re.search(rf"classList\.remove\(\s*['\"]{_MARKER}['\"]", _SHELL_JS)


def test_reveal_survives_a_failed_mount():
    """show() bails early when a partial 404s. The reveal must not be stranded
    behind that return, so it has to run unconditionally (finally/await), not
    only on the success path."""
    tail = _SHELL_JS[_SHELL_JS.index("const initial = keyFromHash()"):]
    assert re.search(r"finally\(|finally\s*{|await\s+show\(", tail), (
        "the mount reveal must run even when show() fails")
