"""Phone-width layout guard for every visitor-facing surface.

Loads each page in headless Chromium at two phone viewports and fails on the
three things a phone user actually hits: the page scrolling sideways, the
workshop hero title hidden under the fixed bars, and the portal's floating
Event Log button covering the live-call card.

Playwright is a dev-only dependency (it is not in requirements.txt, so the
production deploy never installs Chromium). Without it the module skips.

    .venv/bin/pip install playwright && .venv/bin/python -m playwright install chromium
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[1]
APPS = sorted(p.name for p in (ROOT / "web" / "apps").iterdir() if p.is_dir())

PHONES = {
    "iphone": {"width": 390, "height": 844},
    "android": {"width": 360, "height": 800},
}

# Shell-mounted experiences that render inside the portal (not hosted UIs).
SHELL_PAGES = ["/experiences", "/experiences/sidecar",
               "/experiences/assistant_live", "/experiences/veronica",
               "/experiences/order_desk"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """Boot the real ASGI app in a subprocess with the same hermetic env the
    TestClient fixtures use, so Chromium can load it over HTTP."""
    tmp = tmp_path_factory.mktemp("mobile")
    port = _free_port()
    env = {k: v for k, v in os.environ.items()
           if k not in ("SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_PROJECT_ID",
                        "SIGNALWIRE_TOKEN", "SWML_PROXY_URL_BASE",
                        "SIGMOND_SEARCH_URL", "SIGMOND_SEARCH_USER",
                        "SIGMOND_SEARCH_PASSWORD", "SIGMOND_SEARCH_INDEX")}
    # Empty, not absent: main.py's load_dotenv() fills absent variables only.
    env.update({"SIGMOND_SEARCH_URL": "", "SIGMOND_SEARCH_USER": "",
                "SIGMOND_SEARCH_PASSWORD": ""})
    env.update({
        "PORT": str(port),
        "APP_URL": f"http://127.0.0.1:{port}",
        "DATABASE_URL": f"sqlite:///{tmp}/app.db",
        "UTILITY_DB_PATH": f"{tmp}/volt_electric.db",
        "UTILITY_STATE_DB_PATH": f"{tmp}/volt_state.db",
        "CABBY_DB_PATH": f"{tmp}/cabby.db",
        "HOUSECALL_DB_PATH": f"{tmp}/housecall.db",
        "PENNY_DB_PATH": f"{tmp}/penny.db",
        "POSTPROMPT_AUTH_USER": "pp", "POSTPROMPT_AUTH_PASSWORD": "pppw",
        "ADMIN_EMAIL": "admin@sw.com", "ADMIN_PASSWORD": "adminpw",
        "SWML_BASIC_AUTH_USER": "u", "SWML_BASIC_AUTH_PASSWORD": "p",
    })
    # Not main.py: it load_dotenv()s the developer's real .env.
    proc = subprocess.Popen(
        [sys.executable, "-c",
         "from app import create_server; create_server().run()"],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 180
    try:
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail("app subprocess exited during startup")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                time.sleep(0.5)
        else:
            pytest.fail("app did not start listening within 180s")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def _open(browser, server, path, phone):
    ctx = browser.new_context(viewport=PHONES[phone], device_scale_factor=2,
                              is_mobile=True, has_touch=True)
    page = ctx.new_page()
    page.goto(server + path, wait_until="networkidle", timeout=60_000)
    return ctx, page


def _scroll_width(page, phone) -> tuple[int, int]:
    """(page width, device width). Compared against the configured device
    width, not window.innerWidth: a mobile browser zooms OUT to fit content
    that is too wide, which grows innerWidth to match and hides the bug."""
    return (page.evaluate("() => document.documentElement.scrollWidth"),
            PHONES[phone]["width"])


def _widest(page) -> list[str]:
    """Names of elements poking past the right edge, for the failure message."""
    return page.evaluate("""() => {
      const vw = window.innerWidth;
      return [...document.querySelectorAll('body *')].filter(e => {
        const r = e.getBoundingClientRect();
        const cs = getComputedStyle(e);
        return cs.display !== 'none' && r.width > 0 && r.right > vw + 2
          && cs.position !== 'fixed'
          && !e.closest('#connect-drawer,.nav-drawer,.connect-drawer');
      }).slice(0, 8).map(e => e.tagName.toLowerCase()
        + (e.id ? '#' + e.id : '')
        + (typeof e.className === 'string' && e.className
           ? '.' + e.className.trim().split(/\\s+/).slice(0, 2).join('.') : '')
        + ' right=' + Math.round(e.getBoundingClientRect().right));
    }""")


PAGES = ["/"] + SHELL_PAGES + [f"/apps/{a}/" for a in APPS]


@pytest.mark.parametrize("phone", PHONES)
@pytest.mark.parametrize("path", PAGES)
def test_no_horizontal_scroll(browser, server, path, phone):
    ctx, page = _open(browser, server, path, phone)
    try:
        sw, vw = _scroll_width(page, phone)
        assert sw <= vw, f"{path} @{phone}: page is {sw}px wide in a {vw}px viewport; overflowing: {_widest(page)}"
    finally:
        ctx.close()


@pytest.mark.parametrize("phone", PHONES)
def test_workshop_step_no_horizontal_scroll(browser, server, phone):
    """The step view is where the code panes live; the landing alone passing
    proves nothing about it."""
    ctx, page = _open(browser, server, "/", phone)
    try:
        page.locator("#start-workshop-btn").click()
        # The step view is rendered client-side; the code pane is the last
        # thing to land and the thing most likely to push the page wide.
        page.wait_for_selector(".step-section.active .ac-code", timeout=15_000)
        page.wait_for_timeout(300)
        sw, vw = _scroll_width(page, phone)
        assert sw <= vw, f"workshop step @{phone}: {sw}px wide in {vw}px viewport; overflowing: {_widest(page)}"
    finally:
        ctx.close()


@pytest.mark.parametrize("phone", PHONES)
def test_workshop_hero_clears_fixed_bars(browser, server, phone):
    """Two fixed bars (API ticker + topbar) sit above the landing hero. The
    title must start below them, not behind them."""
    ctx, page = _open(browser, server, "/", phone)
    try:
        page.wait_for_selector(".pray-hero .pray-title", timeout=15_000)
        gap = page.evaluate("""() => {
          const bars = ['.api-ticker', '.topbar'].map(s => document.querySelector(s))
            .filter(Boolean).map(e => e.getBoundingClientRect().bottom);
          const h1 = document.querySelector('.pray-hero .pray-title').getBoundingClientRect().top;
          return h1 - Math.max(...bars);
        }""")
        assert gap >= 8, f"hero title sits {-gap:.0f}px under the fixed bars @{phone}"
    finally:
        ctx.close()


@pytest.mark.parametrize("phone", PHONES)
def test_portal_event_log_does_not_cover_hero_card(browser, server, phone):
    ctx, page = _open(browser, server, "/experiences", phone)
    try:
        page.wait_for_selector(".ov-console", timeout=15_000)
        # Scroll the live-call card to the bottom of the viewport, where a
        # bottom-right FAB would collide with it.
        page.evaluate("""() => {
          const c = document.querySelector('.ov-console');
          c.scrollIntoView({block: 'end'});
        }""")
        page.wait_for_timeout(200)
        overlap = page.evaluate("""() => {
          const t = document.getElementById('tools-drawer-toggle');
          if (!t || t.hidden) return 0;
          const a = t.getBoundingClientRect();
          const b = document.querySelector('.ov-console').getBoundingClientRect();
          const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          return (w > 0 && h > 0) ? Math.round(w * h) : 0;
        }""")
        assert overlap == 0, f"Event Log button overlaps the live-call card by {overlap}px² @{phone}"
    finally:
        ctx.close()


# ---- Paste the Dashboard's env block (task 2) ----
#
# The "API Token Created" dialog offers a copyable .ENV block; the connect
# dialog's textarea turns it into three filled fields. Fixtures below are
# obviously fake, and nothing here asserts a token shape (issue #679).

FAKE_TOKEN = "swapi_" + "x" * 36
FAKE_PROJECT = "00000000-0000-0000-0000-000000000000"
FAKE_SPACE = "example.signalwire.com"
FAKE_BLOCK = (f"SIGNALWIRE_SPACE={FAKE_SPACE}\n"
              f"SIGNALWIRE_PROJECT_ID={FAKE_PROJECT}\n"
              f"SIGNALWIRE_API_TOKEN={FAKE_TOKEN}")
# One long line only: the width checks need the textarea still on screen, so
# they paste something that does NOT complete all three values (no receipt).
LONE_TOKEN_BLOCK = f"SIGNALWIRE_API_TOKEN={FAKE_TOKEN}"


def _click_credchip(page):
    """Click the credentials chip in the status strip: the one visible
    control every showcase page mounts (status-bar.js), and the real trigger
    behind both connect surfaces. openConnectUI() there calls
    window.openConnectDrawer on the workshop, or falls back to clicking the
    shell's own (hidden) #connect-open, which is bound to connect.js's
    open()."""
    page.wait_for_selector(".sw-credchip", timeout=15_000)
    page.click(".sw-credchip")


def _open_connect_dialog(page):
    """Open the portal connect dialog via its real trigger. The paste panel
    is the primary path now, so it is open the moment the dialog is."""
    _click_credchip(page)
    page.wait_for_selector("#connect-modal[open]", timeout=15_000)
    page.wait_for_selector("#connect-block", state="visible", timeout=15_000)


def _open_connect_drawer(page):
    """Open the workshop connect drawer via its real trigger (the same
    credentials chip, mounted into the workshop's #api-ticker)."""
    _click_credchip(page)
    page.wait_for_selector("#connect-drawer:not([hidden])", timeout=15_000)
    page.wait_for_selector("#cd-block", state="visible", timeout=15_000)


# A block missing the token line: two of three values, so no receipt.
PARTIAL_BLOCK = (f"SIGNALWIRE_SPACE={FAKE_SPACE}\n"
                 f"SIGNALWIRE_PROJECT_ID={FAKE_PROJECT}")
# Display mask: first 10 characters, then dots. Not a shape check (#679).
MASKED_TOKEN = FAKE_TOKEN[:10] + "\u2022\u2022\u2022\u2022"
# A second obviously fake host, for typing over a field the block filled.
EDITED_SPACE = "typed-by-hand.signalwire.com"


def _paste_block(page, area_id, text):
    """Deliver the block the way a paste does: one insertion carrying every
    character, not one keystroke at a time. The receipt only replaces the
    textarea on a whole-block arrival, so a visitor typing the values out by
    hand is never cut off mid-word."""
    page.click("#" + area_id)
    page.keyboard.insert_text(text)


def test_connect_dialog_paste_shows_the_masked_receipt(browser, server):
    """A complete block fills the three fields, swaps the textarea for the
    receipt, masks the token there, and enables Connect."""
    ctx, page = _open(browser, server, "/experiences", "iphone")
    try:
        _open_connect_dialog(page)
        _paste_block(page, "connect-block", FAKE_BLOCK)
        assert page.input_value("#connect-space") == FAKE_SPACE
        assert page.input_value("#connect-project-id") == FAKE_PROJECT
        assert page.input_value("#connect-token") == FAKE_TOKEN
        page.wait_for_selector("#connect-paste .cred-receipt:not([hidden])",
                               timeout=5_000)
        receipt = page.inner_text("#connect-paste .cred-receipt")
        assert "Read from your .env" in receipt
        assert FAKE_SPACE in receipt
        assert FAKE_PROJECT in receipt
        assert MASKED_TOKEN in receipt
        # The full token never reaches rendered text anywhere on the page.
        assert FAKE_TOKEN not in page.inner_text("body")
        # The textarea itself is out of the way while the receipt stands.
        assert page.locator("#connect-block").is_hidden()
        assert page.is_enabled("#connect-submit")
        # "Change" brings the textarea back with what was pasted.
        page.click("#connect-paste .cred-receipt-change")
        page.wait_for_selector("#connect-block", state="visible", timeout=5_000)
        assert page.input_value("#connect-block") == FAKE_BLOCK

        # A field typed over wins: the block is read again when the visitor
        # clicks away from the textarea, and the edit survives it. "Change"
        # sticks too, because the pasted text itself was never touched.
        page.fill("#connect-space", EDITED_SPACE)
        page.click("#connect-token")          # blurs the textarea
        assert page.input_value("#connect-space") == EDITED_SPACE
        assert page.locator("#connect-paste .cred-receipt").is_hidden()
        assert page.locator("#connect-block").is_visible()

        # Escape leaves nothing behind: no block, no receipt, no field values
        # and no paste highlight when the dialog is opened again.
        page.keyboard.press("Escape")
        # A closed <dialog> is hidden, not absent, so wait on the property.
        page.wait_for_function(
            "() => !document.getElementById('connect-modal').open", timeout=5_000)
        _open_connect_dialog(page)
        assert page.input_value("#connect-block") == ""
        assert page.input_value("#connect-space") == ""
        assert page.input_value("#connect-project-id") == ""
        assert page.input_value("#connect-token") == ""
        assert page.locator("#connect-paste .cred-receipt").is_hidden()
        highlighted = page.evaluate(
            "() => document.querySelectorAll('.connect-form input.is-filled').length")
        assert highlighted == 0
        assert page.is_disabled("#connect-submit")
    finally:
        ctx.close()


def test_connect_drawer_paste_shows_the_masked_receipt(browser, server):
    """Same receipt, same mask, same gate on the workshop drawer."""
    ctx, page = _open(browser, server, "/", "iphone")
    try:
        _open_connect_drawer(page)
        _paste_block(page, "cd-block", FAKE_BLOCK)
        assert page.input_value("#cd-space") == FAKE_SPACE
        assert page.input_value("#cd-project") == FAKE_PROJECT
        assert page.input_value("#cd-token") == FAKE_TOKEN
        page.wait_for_selector("#cd-paste .cred-receipt:not([hidden])",
                               timeout=5_000)
        receipt = page.inner_text("#cd-paste .cred-receipt")
        assert "Read from your .env" in receipt
        assert MASKED_TOKEN in receipt
        assert FAKE_TOKEN not in page.inner_text("body")
        assert page.locator("#cd-block").is_hidden()
        assert page.is_enabled("#cd-connect-btn")
    finally:
        ctx.close()


def test_connect_dialog_partial_paste_reports_what_it_read(browser, server):
    """Two of three values: no receipt, a counted hint, Connect still off."""
    ctx, page = _open(browser, server, "/experiences", "iphone")
    try:
        _open_connect_dialog(page)
        assert page.is_disabled("#connect-submit")
        _paste_block(page, "connect-block", PARTIAL_BLOCK)
        assert page.input_value("#connect-space") == FAKE_SPACE
        assert page.input_value("#connect-project-id") == FAKE_PROJECT
        assert page.input_value("#connect-token") == ""
        assert page.locator("#connect-paste .cred-receipt").is_hidden()
        assert page.locator("#connect-block").is_visible()
        hint = page.inner_text("#connect-paste .cred-paste-hint")
        assert "Read 2 of 3 values. Fill in the rest below." in hint
        assert page.is_disabled("#connect-submit")
        # Typing the missing value by hand completes it without a receipt.
        page.fill("#connect-token", "typed-by-hand")
        assert page.is_enabled("#connect-submit")
        assert page.locator("#connect-paste .cred-receipt").is_hidden()
    finally:
        ctx.close()


def test_connect_drawer_partial_paste_reports_what_it_read(browser, server):
    ctx, page = _open(browser, server, "/", "iphone")
    try:
        _open_connect_drawer(page)
        assert page.is_disabled("#cd-connect-btn")
        _paste_block(page, "cd-block", PARTIAL_BLOCK)
        assert page.locator("#cd-paste .cred-receipt").is_hidden()
        hint = page.inner_text("#cd-paste .cred-paste-hint")
        assert "Read 2 of 3 values. Fill in the rest below." in hint
        assert page.is_disabled("#cd-connect-btn")
    finally:
        ctx.close()


@pytest.mark.parametrize("phone", PHONES)
def test_connect_dialog_paste_targets_are_thumb_sized(browser, server, phone):
    """Credential entry on a phone is thumb work: the paste textarea, its
    disclosure summary, the three inputs, and the submit button all clear
    44px."""
    ctx, page = _open(browser, server, "/experiences", phone)
    try:
        _open_connect_dialog(page)
        heights = page.evaluate("""() => {
          const ids = ['connect-block', 'connect-space', 'connect-project-id',
                       'connect-token', 'connect-submit'];
          const out = {};
          ids.forEach(id => {
            out[id] = document.getElementById(id).getBoundingClientRect().height;
          });
          return out;
        }""")
        for name, height in heights.items():
            assert height >= 44, f"{name} is {height:.0f}px tall @{phone}"
    finally:
        ctx.close()


@pytest.mark.parametrize("phone", PHONES)
def test_connect_dialog_paste_area_stays_inside_the_dialog(browser, server, phone):
    """A long pasted token must not widen the dialog past the viewport, and
    the dialog itself must sit clear of both edges."""
    ctx, page = _open(browser, server, "/experiences", phone)
    try:
        _open_connect_dialog(page)
        page.locator("#connect-block").click()
        page.locator("#connect-block").press_sequentially(LONE_TOKEN_BLOCK, delay=0)
        overflow = page.evaluate("""() => {
          const a = document.getElementById('connect-block').getBoundingClientRect();
          const m = document.getElementById('connect-modal').getBoundingClientRect();
          return Math.round(Math.max(a.right - m.right, m.left - a.left));
        }""")
        assert overflow <= 2, f"paste textarea pokes {overflow}px past the dialog @{phone}"
        sw, vw = _scroll_width(page, phone)
        assert sw <= vw, f"connect dialog widened the page to {sw}px in {vw}px @{phone}"
        margins = page.evaluate("""() => {
          const m = document.getElementById('connect-modal').getBoundingClientRect();
          return {left: m.left, right: window.innerWidth - m.right};
        }""")
        assert margins["left"] >= 12, f"connect dialog has only {margins['left']:.0f}px left margin @{phone}"
        assert margins["right"] >= 12, f"connect dialog has only {margins['right']:.0f}px right margin @{phone}"
    finally:
        ctx.close()


# ---- Workshop connect drawer (task 4): same paste path, same phone checks ----
#
# The drawer is a right-docked slide-in panel (by design flush with the
# actual screen edge, not a floating card), so only its non-anchored (left)
# edge is checked for a breathing-room margin; the anchored edge is checked
# only for "does not overflow past the viewport".


@pytest.mark.parametrize("phone", PHONES)
def test_connect_drawer_paste_targets_are_thumb_sized(browser, server, phone):
    """Same thumb-sizing guarantee as the portal dialog, for the workshop's
    own connect drawer."""
    ctx, page = _open(browser, server, "/", phone)
    try:
        _open_connect_drawer(page)
        heights = page.evaluate("""() => {
          const ids = ['cd-block', 'cd-space', 'cd-project', 'cd-token',
                       'cd-connect-btn'];
          const out = {};
          ids.forEach(id => {
            out[id] = document.getElementById(id).getBoundingClientRect().height;
          });
          return out;
        }""")
        for name, height in heights.items():
            assert height >= 44, f"{name} is {height:.0f}px tall @{phone}"
    finally:
        ctx.close()


@pytest.mark.parametrize("phone", PHONES)
def test_connect_drawer_paste_area_stays_inside_the_drawer(browser, server, phone):
    """A long pasted token must not widen the drawer past the viewport, and
    the drawer must leave a clear margin on its non-anchored edge."""
    ctx, page = _open(browser, server, "/", phone)
    try:
        _open_connect_drawer(page)
        page.locator("#cd-block").click()
        page.locator("#cd-block").press_sequentially(LONE_TOKEN_BLOCK, delay=0)
        overflow = page.evaluate("""() => {
          const a = document.getElementById('cd-block').getBoundingClientRect();
          const d = document.getElementById('connect-drawer').getBoundingClientRect();
          return Math.round(Math.max(a.right - d.right, d.left - a.left));
        }""")
        assert overflow <= 2, f"paste textarea pokes {overflow}px past the drawer @{phone}"
        sw, vw = _scroll_width(page, phone)
        assert sw <= vw, f"connect drawer widened the page to {sw}px in {vw}px @{phone}"
        margins = page.evaluate("""() => {
          const d = document.getElementById('connect-drawer').getBoundingClientRect();
          return {left: d.left, right: window.innerWidth - d.right};
        }""")
        assert margins["left"] >= 12, f"connect drawer has only {margins['left']:.0f}px left margin @{phone}"
        assert margins["right"] >= -0.5, f"connect drawer overflows the right edge by {-margins['right']:.0f}px @{phone}"
    finally:
        ctx.close()
