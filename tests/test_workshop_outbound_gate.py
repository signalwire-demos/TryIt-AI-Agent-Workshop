"""The outbound capstone's login gate must clear on EVERY connect path.

After connecting, the "sign in to place outbound call" card must ungate.
Otherwise the visitor gets no call, and no error either.

The card is `#outbound-card`, static markup inside the persistent
`#cf-section` (not `#app`, so renderAll never rebuilds it). Its CSS is:

    .dir-card--outbound.is-gated      .callme-action-connected { display: none }
    .dir-card--outbound:not(.is-gated) .callme-action-gated    { display: none }

`#callme-status` -- the ONLY element that can report a failure -- lives inside
`.callme-action-connected`. So while `is-gated` sticks, the Place call button
is hidden AND every error message renders into a `display: none` element.
That is why there is "no error": the message is produced and painted
somewhere invisible.

The class is only ever cleared by updateOutboundGate(). Two code paths set
`window._space = { connected: true }`: the connect drawer and the onboarding
wizard. Both must end up calling it, or anyone who connects through the one
that does not stays gated.
"""
import re
from pathlib import Path

WORKSHOP = Path(__file__).parent.parent / "templates" / "workshop.html"


def _html():
    return WORKSHOP.read_text()


def test_the_gate_is_refreshed_after_every_successful_connect():
    """Any path that marks the space connected must refresh the gate, or the
    capstone silently stays locked for a visitor who IS connected."""
    html = _html()
    lines = html.splitlines()
    connects = [i for i, l in enumerate(lines)
                if re.search(r"window\._space\s*=\s*\{\s*connected:\s*true", l)]
    assert connects, "no connect path found -- test is watching the wrong thing"

    unrefreshed = []
    for i in connects:
        # The refresh has to be reachable from this path. renderAll() counts
        # only because it calls updateOutboundGate() itself (asserted below).
        window = "\n".join(lines[i:i + 15])
        if not re.search(r"updateOutboundGate\(\)|renderAll\(\)", window):
            unrefreshed.append(i + 1)

    assert not unrefreshed, (
        f"connect paths at line(s) {unrefreshed} mark the space connected but "
        f"never refresh the outbound gate, so #outbound-card keeps is-gated: "
        f"the Place call button stays hidden and #callme-status (inside the "
        f"hidden block) cannot report why.")


def test_render_all_refreshes_the_outbound_gate():
    """Folding the refresh into renderAll is what makes the rule hold for
    connect paths added later, instead of relying on each one remembering."""
    html = _html()
    start = html.index("function renderAll()")
    # Body runs to the next top-level function declaration.
    nxt = html.find("\nfunction ", start + 1)
    body = html[start:nxt if nxt != -1 else len(html)]
    assert "updateOutboundGate()" in body, (
        "renderAll() does not refresh the outbound gate, so every connect "
        "path has to remember to do it individually")


def test_the_status_line_is_hidden_while_gated():
    """Pins the CSS relationship the first test depends on. If #callme-status
    ever moves out of .callme-action-connected this test should be updated,
    not deleted -- the point is knowing where errors can and cannot appear."""
    html = _html()
    assert ".dir-card--outbound.is-gated .callme-action-connected { display: none; }" in html
    status_at = html.index('id="callme-status"')
    block_at = html.index('class="dir-action callme-action-connected"')
    close_at = html.index("</div>", status_at)
    assert block_at < status_at < close_at


# --- log out of the space, and do it on the way out ------------------------

def test_a_visible_log_out_control_sits_with_the_connected_actions():
    """A Disconnect item already existed, but only inside the account
    dropdown. The visitor who needs it is the one looking at the outbound
    card, so the control has to be reachable without hunting through a menu."""
    html = _html()
    block_at = html.index('class="dir-action callme-action-connected"')
    # To the start of the gated sibling: everything between is the connected
    # block, which is what `is-gated` hides and un-hides as a unit.
    block_end = html.index('class="dir-action callme-action-gated"', block_at)
    block = html[block_at:block_end]
    assert 'id="callme-logout"' in block, (
        "no log-out control in the outbound card's connected block")
    assert re.search(r"log ?out of (the )?space", block, re.I), (
        "the control does not say it logs out of the space")


def test_logging_out_returns_to_the_workshop_credentials():
    """'Log out of space' must land back on the house/workshop creds, not on a
    dead end: /api/space/disconnect clears sw_creds, and require_inbound_creds
    then falls back to the house space, so inbound calling keeps working."""
    html = _html()
    assert "/api/space/disconnect" in html
    # The click handler, wherever it sits and whichever comparison it uses.
    # Anchored on the last mention of the id, since the first is the markup.
    handler_at = html.rindex("callme-logout")
    handler = html[handler_at:handler_at + 400]
    assert "disconnectSpace()" in handler, (
        "the button does not route through the existing disconnect path")


def test_leaving_the_page_logs_the_space_out():
    """Signing in and walking away must not leave credentials live on the
    session for whoever opens the laptop next."""
    html = _html()
    assert 'addEventListener("pagehide"' in html, (
        "no pagehide handler: leaving the page does not log the space out")
    at = html.index('addEventListener("pagehide"')
    handler = html[at:at + 700]
    assert "sendBeacon" in handler, (
        "unload-time logout must use sendBeacon; a normal fetch is cancelled "
        "when the document goes away")
    assert "/api/space/disconnect" in handler
    # bfcache: the page is frozen, not gone, and will be restored intact.
    # Logging out there would sign the visitor out on a back-button return.
    assert "persisted" in handler, (
        "handler does not exempt bfcache freezes (event.persisted)")
