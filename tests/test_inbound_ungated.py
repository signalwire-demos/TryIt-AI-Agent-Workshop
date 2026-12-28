"""Inbound calling is never login-gated; outbound stays gated.

Policy: anyone on the workshop/showcase can call IN to an agent — the
per-step dedicated phone lines render without a session, and browser-call
tokens fall back to the app's own (house) space when the visitor hasn't
connected one. Connecting a space still switches provisioning + minting to
the visitor's own creds (BYO, unchanged). Outbound (Pathfinder's REST dial)
keeps requiring a connected space.
"""
import pytest


def _house(client):
    s = client.app.state.settings
    s.sw_host = "house.signalwire.com"
    s.project_id = "house-proj"
    s.token = "house-tok"
    return s


def _patch_provision(monkeypatch):
    from swx import provision
    calls = {}

    def fake_ensure_handler(creds, key, settings):
        calls["ensure_handler"] = (creds, key)
        return {"resource_id": "res-1", "address_id": "addr-1",
                "address": f"/public/showcase-{key}"}

    def fake_ensure_workshop_handler(creds, slug, settings, session_id, **kw):
        calls["ensure_workshop_handler"] = (creds, slug)
        return {"resource_id": "res-w", "address_id": "addr-w",
                "address": f"/public/workshop-{slug}"}

    def fake_mint_guest_token(creds, addr_id):
        calls["mint_guest_token"] = (creds, addr_id)
        return "guest-tok"

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure_handler)
    monkeypatch.setattr(provision, "ensure_workshop_handler", fake_ensure_workshop_handler)
    monkeypatch.setattr(provision, "mint_guest_token", fake_mint_guest_token)
    return calls


# --- per-step dedicated numbers -----------------------------------------

def test_workshop_numbers_endpoint_is_ungated(client):
    s = client.app.state.settings
    s.step_numbers = {"hello": "+15550001111", "complete": "+15550002222"}
    r = client.get("/api/workshop/numbers")
    assert r.status_code == 200
    body = r.json()
    assert body["numbers"] == {"hello": "+15550001111", "complete": "+15550002222"}
    assert body["anonymous_calling"] is False  # no house creds in test env


def test_workshop_numbers_reports_anonymous_calling_with_house_creds(client):
    s = _house(client)
    s.step_numbers = {}
    r = client.get("/api/workshop/numbers")
    assert r.status_code == 200
    assert r.json() == {"numbers": {}, "anonymous_calling": True}


def test_step_numbers_parse_from_env(monkeypatch):
    from config import Settings
    monkeypatch.setenv("WORKSHOP_STEP_NUMBERS", '{"hello": "+15551230000"}')
    assert Settings.from_env().step_numbers == {"hello": "+15551230000"}


def test_step_numbers_env_garbage_is_empty(monkeypatch):
    from config import Settings
    monkeypatch.setenv("WORKSHOP_STEP_NUMBERS", "not-json")
    assert Settings.from_env().step_numbers == {}


# --- anonymous browser-call tokens: showcase experiences ------------------

def test_token_anonymous_uses_house_space(client, monkeypatch):
    _house(client)
    calls = _patch_provision(monkeypatch)
    r = client.get("/api/token/ginos")
    assert r.status_code == 200
    assert r.json() == {"token": "guest-tok", "address": "/public/showcase-ginos"}
    assert calls["ensure_handler"][0]["project_id"] == "house-proj"
    assert calls["mint_guest_token"][0]["space"] == "house.signalwire.com"


def test_every_dialable_experience_mints_anonymously(client, monkeypatch):
    """The rule, pinned across the whole portal rather than spot-checked on one
    demo: dialing ANY showcase agent inbound never requires a login, because
    inbound rides the house space. Only outbound is gated (see the pathfinder
    and callme tests below).

    A new demo that accidentally reintroduces a login gate for inbound calling
    fails here instead of being found on a live call.
    """
    from experiences.registry import EXPERIENCES
    _house(client)
    _patch_provision(monkeypatch)

    dialable = [e["key"] for e in EXPERIENCES
                if e.get("live") and not e.get("hidden")
                and e.get("provisionable") is not False]
    assert len(dialable) > 5, "registry lookup broke; test would be vacuous"

    gated = {}
    for key in dialable:
        # Each mint counts against the per-session quota, so use a fresh
        # session per experience rather than tripping the rate limiter.
        client.cookies.clear()
        r = client.get(f"/api/token/{key}")
        if r.status_code != 200:
            gated[key] = r.status_code
    assert not gated, f"inbound dialing is login-gated for: {gated}"


def test_token_anonymous_without_house_creds_still_403(client, monkeypatch):
    _patch_provision(monkeypatch)
    r = client.get("/api/token/ginos")
    assert r.status_code == 403
    detail = r.json()["detail"]
    # needs_connected is the flag connect.js keys the modal off.
    assert detail["needs_connected"] is True
    # ...and an operator-facing reason, so the browser stops reporting this
    # whole-app misconfiguration as the bare string "no token".
    assert "Space" in detail["error"]


def test_token_anonymous_does_not_record_claim(client, monkeypatch):
    """"In your space" badges mean the visitor's OWN space — a house-minted
    call must not create one."""
    import db
    from models import EngagementEvent
    _house(client)
    _patch_provision(monkeypatch)
    assert client.get("/api/token/ginos").status_code == 200
    s = db.SessionLocal()
    try:
        n = s.query(EngagementEvent).filter_by(event_type="demo_claimed").count()
    finally:
        s.close()
    assert n == 0


def test_token_connected_visitor_still_wins_over_house(client, monkeypatch):
    from tests.test_token_byo import _connect
    _house(client)
    calls = _patch_provision(monkeypatch)
    _connect(client, monkeypatch)
    assert client.get("/api/token/ginos").status_code == 200
    assert calls["ensure_handler"][0]["project_id"] == "p-1"


# --- anonymous browser-call tokens: workshop steps (relay config) ---------

def test_relay_config_anonymous_uses_house_space(client, monkeypatch):
    _house(client)
    calls = _patch_provision(monkeypatch)
    r = client.get("/api/relay/config?route=hello")
    assert r.status_code == 200
    assert r.json() == {"token": "guest-tok", "destination": "/public/workshop-hello"}
    assert calls["ensure_workshop_handler"][0]["project_id"] == "house-proj"


def test_relay_config_accepts_agent_route_path(client, monkeypatch):
    """The workshop page identifies steps by agent route path ("/hello");
    the endpoint must accept that form, not just the bare slug."""
    _house(client)
    _patch_provision(monkeypatch)
    r = client.get("/api/relay/config?route=%2Fhello")
    assert r.status_code == 200
    assert r.json()["destination"] == "/public/workshop-hello"


def test_relay_config_anonymous_without_house_creds_still_403(client, monkeypatch):
    _patch_provision(monkeypatch)
    r = client.get("/api/relay/config?route=hello")
    assert r.status_code == 403
    detail = r.json()["detail"]
    assert detail["needs_connected"] is True
    assert "Space" in detail["error"]


def test_relay_config_anonymous_is_rate_limited(client, monkeypatch):
    _house(client)
    _patch_provision(monkeypatch)
    client.app.state.settings.token_ip_rate_limit = 1
    assert client.get("/api/relay/config?route=hello").status_code == 200
    assert client.get("/api/relay/config?route=hello").status_code == 429


# --- outbound stays gated --------------------------------------------------

def test_pathfinder_outbound_still_requires_login(client):
    _house(client)
    r = client.post("/api/pathfinder/dial", json={})
    assert r.status_code in (403, 404, 422)
    if r.status_code == 403:
        assert r.json()["detail"] == {"needs_connected": True}


# --- the workshop page renders the dedicated-line state --------------------

def test_workshop_page_ships_shared_dial_state(client):
    html = client.get("/").text
    assert "Dedicated line" in html
    assert "/api/workshop/numbers" in html


# --- hosted apps must be frameable by the shell -----------------------------

def test_hosted_app_pages_allow_same_origin_framing(client):
    """The gallery shell mounts hosted demos (bobbys, ginos, ...) in a
    same-origin iframe; the SDK's blanket X-Frame-Options: DENY breaks every
    one of them with 'refused to connect'. SAMEORIGIN keeps clickjacking
    protection without blocking our own shell."""
    for path in ("/apps/bobbys/", "/experiences"):
        r = client.get(path)
        assert r.status_code == 200
        assert r.headers.get("x-frame-options") == "SAMEORIGIN", path
    # App documents must revalidate: without Cache-Control, browsers
    # heuristically cache them and keep replaying the pre-fix DENY header.
    assert client.get("/apps/bobbys/").headers.get("cache-control") == "no-cache"


# --- outbound capstone: Sigmond calls you (login required) ------------------

def _fake_dial(monkeypatch):
    import routes.workshop_api as wapi
    sent = {}

    def fake_post(url, json=None, auth=None, headers=None, timeout=None):
        sent["url"] = url; sent["json"] = json; sent["auth"] = auth

        class R:
            status_code = 201
            content = b"{}"
            def json(self):
                return {"id": "call-1"}
        return R()

    monkeypatch.setattr(wapi.requests, "post", fake_post)
    return sent


def test_callme_requires_login_even_with_house_creds(client, monkeypatch):
    _house(client)
    _fake_dial(monkeypatch)
    r = client.post("/api/workshop/callme", json={"phone": "+15551234567"})
    assert r.status_code == 403
    assert r.json()["detail"] == {"needs_connected": True}


def test_callme_rejects_bad_phone(client, monkeypatch):
    from tests.test_token_byo import _connect
    _connect(client, monkeypatch)
    _fake_dial(monkeypatch)
    assert client.post("/api/workshop/callme", json={"phone": "911"}).status_code == 400
    assert client.post("/api/workshop/callme", json={"phone": "not-a-phone"}).status_code == 400


def test_callme_dials_visitor_from_their_wizard_number(client, monkeypatch):
    from tests.test_token_byo import _connect
    _connect(client, monkeypatch)
    sent = _fake_dial(monkeypatch)
    # seed the wizard number the setup flow would have stored, on THIS
    # client's session (STORE is a module singleton shared across tests)
    import sessions as sessions_mod
    rec = sessions_mod.STORE.ensure(client.cookies["__Host-sw_session"])
    rec["setup"] = {"phone_number": "+15205550000", "route": "/hello"}
    r = client.post("/api/workshop/callme", json={"phone": "+15551234567"})
    assert r.status_code == 200, r.text
    assert sent["url"] == "https://demo.signalwire.com/api/calling/calls"
    assert sent["auth"] == ("p-1", "tok-1")
    params = sent["json"]["params"]
    assert params["to"] == "+15551234567"
    assert params["from"] == "+15205550000"
    assert "/agents/workshop/complete" in params["url"]


# --- anonymous relay handlers are ONE shared handler per step on the house space --

def _patch_handler_layer(monkeypatch):
    from swx import provision
    calls = {}
    monkeypatch.setattr(provision, "client_for", lambda creds: object())
    monkeypatch.setattr(provision, "authed_url",
                        lambda settings, path: f"https://x.example{path}")

    def fake_ensure(client, name, target_url, prefer_video, allow_repoint=True):
        calls["name"] = name
        calls["target_url"] = target_url
        # Recorded so the caller can assert the ephemeral-origin guard is
        # actually being threaded through, not just accepted.
        calls["allow_repoint"] = allow_repoint
        return {"resource_id": "r", "address_id": "a", "address": "/public/x"}

    monkeypatch.setattr(provision, "_ensure_handler_with_client", fake_ensure)
    monkeypatch.setattr(provision, "mint_guest_token", lambda creds, aid: "tok")
    return calls


def test_anonymous_relay_handler_is_shared_and_sessionless(client, monkeypatch):
    """Per-session handlers were never deleted, so the house space grew one
    resource per visitor per step, each URL holding that visitor's session
    cookie value. The shared handler's URL must carry no session at all: the
    browser dial's userVariables carry it, and a constant URL is what stops
    one visitor's mint from repointing another's call."""
    _house(client)
    calls = _patch_handler_layer(monkeypatch)
    assert client.get("/api/relay/config?route=hello").status_code == 200
    sid = client.cookies["__Host-sw_session"]
    assert calls["name"] == "showcase-workshop-hello"
    assert "sid=" not in calls["target_url"]
    assert sid not in calls["target_url"]


def test_anonymous_relay_handler_url_is_identical_across_sessions(client, monkeypatch):
    """Two visitors minting the same step must produce the same name and URL,
    or the second mint would repoint the first visitor's live handler."""
    _house(client)
    calls = _patch_handler_layer(monkeypatch)
    assert client.get("/api/relay/config?route=hello").status_code == 200
    first = (calls["name"], calls["target_url"])
    client.cookies.clear()
    assert client.get("/api/relay/config?route=hello").status_code == 200
    assert (calls["name"], calls["target_url"]) == first


def test_connected_relay_handler_keeps_stable_name(client, monkeypatch):
    from tests.test_token_byo import _connect
    _connect(client, monkeypatch)
    calls = _patch_handler_layer(monkeypatch)
    assert client.get("/api/relay/config?route=hello").status_code == 200
    assert calls["name"] == "showcase-workshop-hello"
    # The visitor's own space keeps ?sid=: the number wizard routes a phone
    # number to this handler, and a PSTN call carries no userVariables.
    assert f"sid={client.cookies['__Host-sw_session']}" in calls["target_url"]


# --- the dial strip never offers a login as the way to call in -----------
#
# This regressed repeatedly: with WORKSHOP_STEP_NUMBERS unset (the normal
# deployment), renderDialStrip() fell to a branch headed "No number connected
# yet" whose call to action was "Log in to connect a number". The workshop runs
# on the house credentials and browser calling already works anonymously, so a
# login is never a prerequisite for inbound. These scan the template source
# because the strip is rendered client-side; there is no server response to
# assert against.

import pathlib
import re

_WORKSHOP_HTML = (pathlib.Path(__file__).resolve().parent.parent
                  / "templates" / "workshop.html").read_text()


def _dial_strip_source() -> str:
    """The body of renderDialStrip(), where the inbound CTA is chosen."""
    start = _WORKSHOP_HTML.index("function renderDialStrip(")
    end = _WORKSHOP_HTML.index("\nfunction ", start + 1)
    return _WORKSHOP_HTML[start:end]


def test_dial_strip_has_no_login_call_to_action():
    strip = _dial_strip_source()
    assert "ds-login-link" not in strip
    assert not re.search(r"\bLog in\b", strip), (
        "the dial strip must not tell a visitor to log in to place an "
        "inbound call; inbound rides the house credentials")


def test_no_number_connected_yet_copy_is_gone_from_the_workshop():
    assert "No number connected yet" not in _WORKSHOP_HTML


def test_login_cta_is_not_bound_anywhere_in_the_workshop():
    """The click binder is as much a regression surface as the markup: leaving
    it wired invites the next edit to re-emit the class."""
    assert "ds-login-link" not in _WORKSHOP_HTML


def test_get_a_number_cta_stays_for_connected_visitors_only():
    """Attaching a number to your OWN space is the one place login legitimately
    matters, so that CTA must stay behind a connected check — never offered as
    the way to make an inbound call."""
    strip = _dial_strip_source()
    assert "ds-number-link" in strip
    idx = strip.index("ds-number-link")
    # The gate precedes the CTA, so the CTA lives in the connected-only
    # branch. Asserted on the gate rather than on `) return "";` because the
    # logged-out branch returns a visible notice instead of nothing.
    # Rendering nothing there would hide an outage on the live site.
    assert "sp.connected !== true" in strip[:idx]
    assert "Dedicated line unavailable on this deployment." in strip[:idx], (
        "the logged-out branch must return its own notice before this CTA, "
        "not fall through to it")


def test_dedicated_line_is_offered_before_anything_else():
    """The provisioned number is the answer to "how do I call this version";
    it must be reached before any fallback branch."""
    strip = _dial_strip_source()
    assert strip.index("_stepNumbers") < strip.index("sp.connected")


def test_no_competing_browser_call_strip():
    """No second, differently-shaped STRIP saying the same thing as the
    number — that is what was removed when every step got a permanent line,
    and it stays removed."""
    strip = _dial_strip_source()
    assert "Browser call" not in strip
    assert strip.count("dial-strip") == 2, (
        "the no-number branch renders one strip per login state; a third "
        "would be the competing browser-call strip coming back")


def test_the_no_number_branch_still_offers_the_browser_call():
    """The orb is NOT a substitute for the line — it is the only call path
    left when the line is missing, so it must never be withheld.

    If renderVoiceOrb were reachable only from renderNumberStrip, "no
    dedicated line" would silently also mean "no browser call", even though
    browser calling is served by /api/relay/config and needs no number, no
    login and no database. One missing quote in the WORKSHOP_STEP_NUMBERS
    secret empties the numbers map, and every step card would lose both
    buttons at once. Nothing competes with the number in this branch,
    because there is no number.
    """
    strip = _dial_strip_source()
    before, _, after = strip.partition("sp.connected !== true")
    assert "renderVoiceOrb" in before, (
        "the orb must be resolved before the login-state split, so BOTH "
        "no-number branches render it")
    assert after.count("ds-actions") == 2, (
        "both no-number branches (anonymous and connected) must carry the orb")


def test_the_no_number_branch_only_claims_the_phone_line_is_missing():
    """With the orb present, "Dedicated line unavailable" alone reads as "you
    cannot call this at all" — which is exactly the wrong conclusion."""
    strip = _dial_strip_source()
    assert "Talk from your browser. Dedicated phone line unavailable" in strip


# --- the two call buttons must stay visually distinct --------------------
#
# They were near-twins: the tap-to-dial badge and the browser-call button both
# rendered DIAL_PHONE_SVG in the same blue at opposite ends of one strip, and
# only the phone number had words next to it. The faster path (browser, no
# phone, no dialing) read as the lesser control.

def _voice_orb_source() -> str:
    start = _WORKSHOP_HTML.index("function renderVoiceOrb(")
    end = _WORKSHOP_HTML.index("\nfunction ", start + 1)
    return _WORKSHOP_HTML[start:end]


def test_browser_call_does_not_reuse_the_dial_handset_icon():
    orb = _voice_orb_source()
    assert "MIC_SVG" in orb
    assert "DIAL_PHONE_SVG" not in orb, (
        "the browser-call button must not wear the same handset as the "
        "tap-to-dial badge")


def test_browser_call_button_is_labelled():
    """A bare circle advertises nothing. The label is what makes it clickable
    to a sighted visitor; the aria-label alone never was."""
    orb = _voice_orb_source()
    assert "Talk now" in orb
    assert "No phone needed" in orb
    for state in ("idle", "connecting", "live"):
        assert f'data-state="{state}"' in orb


def test_call_state_hooks_survive_the_restyle():
    """bootVoiceOrbs/_orbDrawLoop drive the call off these hooks; losing one
    silently breaks connecting/live rendering rather than failing loudly."""
    orb = _voice_orb_source()
    for hook in ("voice-orb", "orb-canvas", "orb-glyph", "data-orb-route"):
        assert hook in orb


def test_attract_pulse_is_on_the_browser_call_not_the_dial_badge():
    """Only one control per strip should ask to be clicked, and it should be
    the instant one."""
    assert ".voice-orb::after" in _WORKSHOP_HTML
    assert ".ds-badge::after" not in _WORKSHOP_HTML


def test_pulse_is_suppressed_for_reduced_motion():
    """There are many reduced-motion blocks; find the rule that silences the
    attract ring and confirm it really sits inside one (brace-depth counted,
    since the media query contains nested rules of its own)."""
    marker = ".voice-orb::after { animation: none"
    assert marker in _WORKSHOP_HTML
    at = _WORKSHOP_HTML.index(marker)
    opened = _WORKSHOP_HTML.rindex("@media (prefers-reduced-motion", 0, at)
    depth, i = 0, _WORKSHOP_HTML.index("{", opened)
    while i < at:
        if _WORKSHOP_HTML[i] == "{":
            depth += 1
        elif _WORKSHOP_HTML[i] == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    assert depth > 0, "the reduced-motion override is not inside the media query"


# --- one call, one way to end it -----------------------------------------

def _callbar_source() -> str:
    start = _WORKSHOP_HTML.index("function _orbInjectCallbar(")
    end = _WORKSHOP_HTML.index("\nfunction ", start + 1)
    return _WORKSHOP_HTML[start:end]


def test_call_bar_has_no_second_hangup_button():
    """The call button itself turns into "End call" while live. A second
    hang-up in the bar two inches away made it ambiguous which one actually
    ends the call."""
    assert "cb-end" not in _WORKSHOP_HTML
    bar = _callbar_source()
    assert "orbStop" not in bar, "the bar must not wire its own hang-up"


def test_end_call_is_still_reachable_from_the_call_button():
    """Removing the bar's button must not remove the only way to hang up."""
    orb = _voice_orb_source()
    assert 'data-state="live"' in orb and "End call" in orb
    assert "orbStop" in _WORKSHOP_HTML   # still bound, on the orb click path


# --- mute is an icon toggle ----------------------------------------------

def test_mute_is_a_microphone_icon_not_a_word():
    bar = _callbar_source()
    assert "cb-mute" in bar
    assert "MIC_SVG" in bar and "MIC_OFF_SVG" in bar
    assert ">Mute<" not in bar, "mute should be an icon, not a text label"


def test_mute_toggle_exposes_pressed_state():
    """aria-pressed is both the a11y contract and what the CSS keys the muted
    (fuchsia, struck-through mic) styling off."""
    bar = _callbar_source()
    assert 'aria-pressed="false"' in bar
    assert '.cb-mute[aria-pressed="true"] .cb-mute-off { display: block; }' in _WORKSHOP_HTML
    assert '.cb-mute[aria-pressed="true"] .cb-mute-on { display: none; }' in _WORKSHOP_HTML


def test_mute_applies_the_local_track_before_the_sdk_command():
    """The track-level mute is what actually stops outgoing audio, so it must
    run first and decide the outcome.

    The opposite shape (audioMute feature-detected, track.enabled in the
    `else`) is broken: the SDK Proxy always exposes audioMute, so the `else`
    is unreachable and a capability rejection only shows an error. Behavioural
    coverage lives in tests/test_workshop_mute.py, which executes the
    function; this stays as a cheap ordering guard.
    """
    start = _WORKSHOP_HTML.index("async function _orbToggleMute(")
    src = _WORKSHOP_HTML[start:_WORKSHOP_HTML.index("\nasync function ", start + 1)]
    assert "audioMute" in src and "audioUnmute" in src
    # Local mute first, SDK command second.
    assert src.index("_orbSetLocalMute") < src.index("audioMute")
    # A failed toggle must not leave the button lying about the real state.
    assert src.index("showToast") < src.index('setAttribute("aria-pressed"')
    # The helper it delegates to owns the track-level work.
    helper_start = _WORKSHOP_HTML.index("function _orbSetLocalMute(")
    helper = _WORKSHOP_HTML[helper_start:_WORKSHOP_HTML.index("\n}", helper_start)]
    assert "getSenders" in helper and "track.enabled" in helper


# --- device pickers ------------------------------------------------------

def test_device_pickers_use_icons_not_monospace_captions():
    bar = _callbar_source()
    assert "cb-dev-icon" in bar
    assert "SPEAKER_SVG" in bar
    assert "cb-dev-label" not in _WORKSHOP_HTML, "the old caption rule is dead"


def test_device_select_chrome_is_removed_in_favour_of_the_pill():
    """The select keeps the custom chevron but drops its own border/background
    so the surrounding .cb-dev pill is the only visible control."""
    idx = _WORKSHOP_HTML.index("  .cb-select {")
    rule = _WORKSHOP_HTML[idx:_WORKSHOP_HTML.index("}", idx)]
    assert "appearance: none" in rule
    assert "border: 0" in rule
    assert "background: transparent" in rule


# --- an unprovisioned deployment must SAY so, not render nothing -----------
#
# Lines provisioned against a different database (a dev workspace's) leave
# prod's /api/workshop/numbers serving {}, so renderDialStrip falls through to
# its no-number branch. If that branch returned "" for a logged-out visitor,
# every card would look exactly like a card never meant to have a number,
# and nobody reviewing the live site would notice.

def _reset_line_warning():
    import routes.workshop_api as wapi
    wapi._warned_no_lines = False


def test_unprovisioned_step_renders_a_notice_not_an_empty_string():
    """The logged-out no-number branch must emit a visible strip. Returning ""
    would make an outage invisible."""
    assert 'data-unprovisioned="1"' in _WORKSHOP_HTML
    assert "Dedicated line unavailable on this deployment." in _WORKSHOP_HTML
    # The old silent early-return must not come back.
    assert "if (sp.connected !== true) return \"\";" not in _WORKSHOP_HTML


def test_workshop_page_warns_the_console_when_lines_are_missing():
    """Whoever is standing in front of the live site wondering where the
    number went should be told, with the remediation."""
    assert "warnUnprovisionedLines" in _WORKSHOP_HTML
    assert "provision_workshop_lines" in _WORKSHOP_HTML
    assert "WORKSHOP_STEP_NUMBERS" in _WORKSHOP_HTML
    # Once per page, not once per step card.
    assert "_warnedUnprovisionedLines" in _WORKSHOP_HTML


def test_numbers_endpoint_warns_when_house_creds_exist_but_no_lines(client, caplog):
    """House creds are what make the lines dialable, so creds-and-no-numbers
    is always a misconfiguration — provisioning was never run HERE."""
    _reset_line_warning()
    s = _house(client)
    s.step_numbers = {}
    with caplog.at_level("WARNING", logger="routes.workshop_api"):
        assert client.get("/api/workshop/numbers").status_code == 200
    assert "no workshop lines on this deployment" in caplog.text
    assert "provision_workshop_lines" in caplog.text


def test_numbers_endpoint_warns_only_once_per_process(client, caplog):
    """The endpoint is polled on every page load; a per-request warning would
    bury the deploy log instead of flagging anything."""
    _reset_line_warning()
    s = _house(client)
    s.step_numbers = {}
    with caplog.at_level("WARNING", logger="routes.workshop_api"):
        for _ in range(3):
            client.get("/api/workshop/numbers")
    assert caplog.text.count("no workshop lines on this deployment") == 1


def test_numbers_endpoint_stays_quiet_when_lines_are_provisioned(client, caplog):
    _reset_line_warning()
    s = _house(client)
    s.step_numbers = {"hello": "+15550001111"}
    with caplog.at_level("WARNING", logger="routes.workshop_api"):
        assert client.get("/api/workshop/numbers").status_code == 200
    assert "no workshop lines" not in caplog.text


def test_numbers_endpoint_stays_quiet_without_house_creds(client, caplog):
    """A local run with no credentials at all is not a misconfiguration —
    there is nothing for the lines to live on. Warning there would train
    everyone to ignore the message."""
    _reset_line_warning()
    s = client.app.state.settings
    s.sw_host = s.project_id = s.token = ""
    s.step_numbers = {}
    with caplog.at_level("WARNING", logger="routes.workshop_api"):
        assert client.get("/api/workshop/numbers").status_code == 200
    assert "no workshop lines" not in caplog.text


# --- the outbound capstone buys a number when the space has none -----------
#
# On a space with no phone number, the outbound capstone cannot place a call.
# A 400 saying "get a number first" is correct, but a workshop attendee
# cannot act on it mid-demo -- the capstone is the last thing they do. Buy
# one and keep going.

def _no_numbers(monkeypatch, owned=()):
    """The visitor's space owns `owned` and nothing else."""
    from swx import provision

    class _Client:
        class phone_numbers:
            @staticmethod
            def list(**kw):
                return {"data": [{"number": n} for n in owned]}
    monkeypatch.setattr(provision, "client_for", lambda creds: _Client())


def test_callme_buys_a_number_when_the_space_has_none(client, monkeypatch):
    from tests.test_token_byo import _connect
    from swx import provision
    import routes.workshop_api as wapi
    _connect(client, monkeypatch)
    sent = _fake_dial(monkeypatch)
    _no_numbers(monkeypatch)
    bought = {}
    monkeypatch.setattr(wapi.provision, "search_available",
                        lambda creds, area_code, limit=8: [
                            {"phone_number": "+13125550142"},
                            {"phone_number": "+13125550143"}])

    def fake_purchase(creds, e164):
        bought["e164"] = e164
        return {"id": "pn-1", "e164": e164, "friendly_name": ""}
    monkeypatch.setattr(wapi.provision, "purchase_number", fake_purchase)

    r = client.post("/api/workshop/callme", json={"phone": "+15551234567"})

    assert r.status_code == 200, r.text
    assert bought["e164"] == "+13125550142"          # first search result
    assert sent["json"]["params"]["from"] == "+13125550142"
    assert r.json().get("purchased") == "+13125550142"


def test_callme_does_not_buy_when_the_space_already_owns_one(client, monkeypatch):
    """A repeat visitor must never be charged twice. An owned number wins over
    any purchase path, even with no wizard number stored on the session."""
    from tests.test_token_byo import _connect
    import routes.workshop_api as wapi
    _connect(client, monkeypatch)
    sent = _fake_dial(monkeypatch)
    _no_numbers(monkeypatch, owned=["+15205550000"])

    def explode(*a, **k):
        raise AssertionError("must not purchase when a number is already owned")
    monkeypatch.setattr(wapi.provision, "search_available", explode)
    monkeypatch.setattr(wapi.provision, "purchase_number", explode)

    r = client.post("/api/workshop/callme", json={"phone": "+15551234567"})

    assert r.status_code == 200, r.text
    assert sent["json"]["params"]["from"] == "+15205550000"
    assert "purchased" not in r.json()


def test_callme_says_so_when_no_number_is_available_to_buy(client, monkeypatch):
    """Search coming back empty is the one case that still cannot place a
    call. It must fail loudly rather than repeat the silent no-op."""
    from tests.test_token_byo import _connect
    import routes.workshop_api as wapi
    _connect(client, monkeypatch)
    _fake_dial(monkeypatch)
    _no_numbers(monkeypatch)
    monkeypatch.setattr(wapi.provision, "search_available",
                        lambda creds, area_code, limit=8: [])

    r = client.post("/api/workshop/callme", json={"phone": "+15551234567"})

    assert r.status_code == 400
    assert "number" in r.json()["detail"].lower()
