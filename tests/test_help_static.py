"""Static checks and the node harness for the Workshop help card and call widget
(web/help-panel.js, help-panel.css, help-call.js, help-call.css)."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
FILES = ("help-panel.js", "help-panel.css", "help-call.js", "help-call.css")
SRC = {n: (WEB / n).read_text() for n in FILES}
PANEL_JS, PANEL_CSS, CALL_JS, CALL_CSS = (SRC[n] for n in FILES)


@pytest.mark.parametrize("name", FILES)
def test_no_foreign_prefixes_or_green(name):
    text = SRC[name]
    assert not re.search(r"\bsp-|--sp-|scw-|sigmond|support-open", text, re.I), name
    assert "#22c55e" not in text.lower(), name


@pytest.mark.parametrize("name,prefix", [("help-panel.css", "hp-"), ("help-call.css", "hcw-")])
def test_css_has_no_bare_element_selectors(name, prefix):
    css = re.sub(r"/\*.*?\*/", "", SRC[name], flags=re.S)
    css = re.sub(r"@keyframes\s+[\w-]+\s*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)  # keyframe stops
    selectors = []
    for m in re.finditer(r"([^{}]+)\{", css):
        head = m.group(1).strip()
        if head.startswith("@"):
            continue
        selectors += [x.strip() for x in head.split(",") if x.strip()]
    assert selectors
    for sel in selectors:
        assert "." + prefix in sel, f"{name}: selector without a {prefix} class: {sel}"
        # the first compound must carry the class, or be the one allowed body modifier class
        first = re.split(r"[\s>+~]", sel)[0]
        assert "." + prefix in first or first.startswith("body." + prefix), f"{name}: leading bare element: {sel}"


def test_css_tokens_and_colors():
    assert "var(--sw-card" in PANEL_CSS and "var(--sw-blue" in PANEL_CSS and "var(--sw-cyan" in PANEL_CSS
    assert "--hp-danger: #dc2626" in PANEL_CSS and "#dc2626" in CALL_CSS
    ft = PANEL_CSS.split(".hp-ft {")[1].split("}")[0]           # approved pills: transparent, 1px #73737e border
    assert "background: transparent" in ft and "border: 1px solid var(--hp-control)" in ft
    assert "--hp-control: #73737e" in PANEL_CSS
    assert ".hp-ft:hover:not(:disabled) { background: var(--hp-raised); }" in PANEL_CSS
    sized = PANEL_CSS.split(".hp-card.hp-sized {")[1].split("}")[0]
    assert "vw" not in sized and "vh" not in sized             # the script clamps against the zoom-corrected viewport
    assert "--hcw-z" in CALL_CSS
    assert "z-index: 210" in PANEL_CSS and "z-index: 9600" in CALL_CSS
    assert "right: 16px; top: 50%" in PANEL_CSS and "bottom: 96px" in PANEL_CSS
    assert "hp-away" in PANEL_CSS


def test_panel_endpoints_and_contract():
    assert "/api/help/chat" in PANEL_JS and "/api/help/history" in PANEL_JS
    assert "/api/support" not in PANEL_JS
    assert "window.HelpPanel = { mount: mount }" in PANEL_JS
    assert "opts.onVoice" in PANEL_JS and "opts.onVideo" in PANEL_JS and "setCallState" in PANEL_JS
    assert "innerHTML" not in PANEL_JS
    assert "'Workshop help'" in PANEL_JS
    assert "sessionStorage.getItem('hp-seen')" in PANEL_JS and "'hp-size'" in PANEL_JS
    assert "r.ok ? r.json() : []" in PANEL_JS             # a throttled history is an object: treat as empty
    assert "connect-drawer" in PANEL_JS and "MutationObserver" in PANEL_JS
    assert "u.protocol === 'https:'" in PANEL_JS


def test_call_widget_endpoints_dial_and_pin():
    assert "/api/relay/config?route=" in CALL_JS and '"help-video"' in CALL_JS and '"help"' in CALL_JS
    assert "/api/support" not in CALL_JS and "call-token" not in CALL_JS
    assert "https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5" in CALL_JS
    assert "receiveVideo: isVideo" in CALL_JS and "negotiateVideo: isVideo" in CALL_JS
    assert 'var isVideo = mode === "video"' in CALL_JS
    assert "showcase_session_id: global.SHOWCASE_SESSION_ID" in CALL_JS
    assert 'channel: isVideo ? "video" : "audio"' in CALL_JS and "autoGainControl: false" in CALL_JS
    assert "global.HelpCall" in CALL_JS and "StepCall" not in CALL_JS and "SupportCall" not in CALL_JS
    assert "10 * 60 * 1000" in CALL_JS and "pagehide" in CALL_JS
    assert CALL_JS.count('document.createElement("script")') == 1
    assert "isTransientDialError(e) && !isRetry" in CALL_JS and "run(mode, opts, { isRetry: true, reuse: s })" in CALL_JS


def test_call_widget_hangs_up_previous_call_before_dialing():
    body = CALL_JS[CALL_JS.index("async function run("):]
    assert body.index("finish(current") < body.index("client.dial(")


def _harness():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    out = subprocess.run(["node", str(ROOT / "tests/js/help_call_harness.js"), str(WEB / "help-call.js")],
                         capture_output=True, text=True, timeout=60, check=True).stdout
    return {r["name"]: r for r in json.loads(out)}


def test_node_check_both_js_files():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    for n in ("help-panel.js", "help-call.js"):
        subprocess.run(["node", "--check", str(WEB / n)], check=True)


def test_failure_paths_report_error_exactly_once():
    by = _harness()
    for name in ("sdk-fails-twice", "sdk-fails-once-then-loads", "token-503", "token-503-message",
                 "token-network-error", "mic-denied"):
        r = by[name]
        errors = [e for e in r["events"] if e[0] == "error"]
        assert len(errors) == 1 and r["events"][-1][0] == "error", name
        assert r["modalAtStarting"] is True, name
        assert r["modalGoneAfter"] and not r["bodyLocked"], name
        assert r["focusReturned"] and r["keyListeners"] == 0, name
    assert by["sdk-fails-twice"]["scriptsInjected"] == 2          # one fresh retry, then give up
    assert by["sdk-fails-twice"]["events"][-1][1] == "Could not load the call library."
    assert by["sdk-fails-once-then-loads"]["scriptsInjected"] == 2
    assert "microphone" in by["mic-denied"]["events"][-1][1]
    assert by["token-503"]["scriptsInjected"] == 0
    assert by["token-503-message"]["events"][-1][1] == "This version is offline right now."


def test_video_modal_full_call():
    r = _harness()["full-call"]
    ui = r["ui"]
    assert [e[0] for e in r["events"]] == ["starting", "in-call", "ended"]
    assert (ui["role"], ui["ariaModal"], ui["labelledby"]) == ("dialog", "true", "hcw-title")
    assert ui["title"] == "Workshop help" and ui["status"] == "In call"
    assert ui["hasVideo"] is True and ui["poster"] is False
    assert ui["micOptions"] == 2 and ui["micVisible"] and ui["spkOptions"] == 1 and ui["spkVisible"]
    assert ui["meters"] and ui["focusOnEnd"]
    assert ui["zoomVar"] == "0.8"                                       # modal sizing follows the body zoom
    assert ui["muted"] == {"track": False, "label": "Unmute", "aria": "true", "status": "Microphone muted"}
    assert ui["unmuted"] is True and ui["micSwitchedTo"] == "m2"
    assert ui["tabWrapFocus"] and ui["shiftTabWrapFocus"]
    assert ui["afterEsc"] == {"status": "Call ended", "stillOpen": True, "hungUp": True, "endDisabled": True}
    assert ui["closedAfterDelay"] and r["modalGoneAfter"] and r["focusReturned"] and r["ctxClosed"]


def test_restart_keeps_one_modal():
    r = _harness()["restart-replaces-modal"]
    assert r["modalCount"] == 1 and r["firstHungUp"] is True


def test_voice_is_inline_and_end_clears_the_row():
    r = _harness()["inline-call"]
    i = r["inl"]
    assert [e[0] for e in r["events"]] == ["starting", "in-call", "ended"]
    assert r["modalAtStarting"] is False and i["noModal"]
    assert i["rootClassBefore"] and i["hiddenWhileConnecting"] and i["visible"]
    assert i["lanes"] and i["noVideoOrPoster"] and i["micOptions"] == 2 and i["pillsVisible"] == [True, True]
    assert i["muted"] == {"track": False, "aria": "true", "label": "Unmute microphone"}
    assert i["unmuted"] == {"track": True, "aria": "false", "label": "Mute microphone"}
    assert i["micSwitchedTo"] == "m2" and i["setMuted"]
    assert i["focusUntouched"] and i["rowGoneImmediately"] and i["hungUp"]


def test_modes_dial_options_tokens_and_one_live_call():
    r = _harness()["modes"]
    s = r["seen"]
    assert r["modalAtStarting"] is False and s["inline"] and s["pills"]     # voice: inline, no modal
    assert s["dial1"] == {"audio": True, "video": False, "receiveVideo": False, "negotiateVideo": False,
                          "uv": {"showcase_session_id": "sess-123", "step": "staging-tools", "channel": "audio"}}
    assert s["dial2"]["video"] is False and s["dial2"]["receiveVideo"] is True and s["dial2"]["negotiateVideo"] is True
    assert s["dial2"]["uv"] == {"showcase_session_id": "sess-123", "step": "staging-hello", "channel": "video"}
    assert s["dial3"]["receiveVideo"] is False and s["dial3"]["uv"]["step"] == "staging-complete"
    assert s["dest1"] == "/public/x"
    assert s["urls"] == ["/api/relay/config?route=help", "/api/relay/config?route=help-video",
                         "/api/relay/config?route=help"]
    # one live call: the voice call is hung up and its row removed before the video modal; same again after
    assert s["voiceHungUp"] and s["voiceRowGone"] and s["videoModal"] is True
    assert s["videoPoster"] == "Workshop help"
    assert s["videoHungUp"] and s["secondRow"]


def test_panel_hangup_available_while_connecting():
    assert "'Cancel'" in PANEL_JS and "btn.disabled = otherBusy;" in PANEL_JS
    assert "!e.defaultPrevented" in PANEL_JS                   # Esc in the video modal does not also close the card
    assert "String(data.reply || '')" in PANEL_JS and "if (next.length)" in PANEL_JS


def test_call_widget_timers_and_start_signature():
    assert "CONNECT_TIMEOUT_MS = 30 * 1000" in CALL_JS and "Couldn't connect. Try again." in CALL_JS
    run = CALL_JS[CALL_JS.index("async function run("):]
    assert run.index("AUTO_HANGUP_MS") < run.index("client.dial(")   # the cap starts before the dial resolves
    assert "start: function (o) {" in CALL_JS and "run(o && o.mode" in CALL_JS and "o, i)" not in CALL_JS
    assert 'removeEventListener("track"' in CALL_JS
    assert 's.onState("ended")' in CALL_JS                       # pagehide tells the page


def test_ghost_call_paths():
    by = _harness()
    r = by["end-during-token-fetch"]
    assert [e[0] for e in r["events"]] == ["starting", "ended"] and r["scriptsInjected"] == 0
    r = by["dial-resolves-after-end"]
    assert r["lateHungUp"] is True and [e[0] for e in r["events"]] == ["starting", "ended"]
    r = by["dial-timeout-retry"]
    assert r["dialsAfterRetry"] == 2 and not [e for e in r["events"] if e[0] == "error"]
    r = by["end-during-retry-delay"]
    assert r["dialsTotal"] == 1 and [e[0] for e in r["events"]] == ["starting", "ended"]
    r = by["connect-timeout"]
    assert r["fired"] and r["hungUp"] and r["events"] == [["starting", None], ["error", "Couldn't connect. Try again."]]
    assert 30000 in r["timerMs"] and 600000 in r["timerMs"]
    r = by["auto-hangup"]
    assert r["capArmedBeforeConnect"] and r["connectTimerCleared"] and r["fired"] and r["hungUp"]
    assert [e[0] for e in r["events"]] == ["starting", "in-call", "ended"]
    r = by["pagehide"]
    assert r["hungUp"] and r["events"][-1][0] == "ended"
