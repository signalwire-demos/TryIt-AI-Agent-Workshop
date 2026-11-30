"""Static scan: every demo entry script must expose the init/teardown module
contract the shell relies on to mount and, crucially, tear down (hang up) a
demo on switch. There is no JS unit runner in this repo, so we assert the
contract at the source level."""
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"

# Real entry scripts.
# blackjack, guacamole, ginos, bobbys, afterhours, and utility are no longer
# here: they are hosted verbatim (Tasks 3-8) in an iframe via /apps/<key>/,
# so they never register window.SHOWCASE_DEMOS and have no shell-mounted
# init/destroy contract to check.
CASES = {
    "concierge": WEB / "concierge.js",
    "sidecar": WEB / "sidecar" / "app.js",
    "order_desk": WEB / "order_desk" / "app.js",
    "housecall": WEB / "housecall.js",
    "penny": WEB / "penny.js",
}


def test_each_demo_registers_contract():
    for key, path in CASES.items():
        src = path.read_text()
        assert "window.SHOWCASE_DEMOS" in src, key
        assert f'"{key}"' in src or f"'{key}'" in src, key
        assert "destroy" in src, key
        # No load-time global grab that assumes a full standalone page; the
        # shell mounts a fragment and passes it in, so lookups must be scoped.
        assert "document.getElementById('connect-btn')" not in src, key
        assert 'document.getElementById("connect-btn")' not in src, key


def test_each_demo_teardown_hangs_up_the_call():
    """destroy() must call the ShowcaseCall's destroy() (which hangs up and
    releases the constructor's window listeners) so a live or in-flight call
    is hung up, and the instance released, before the next demo mounts."""
    for key, path in CASES.items():
        src = path.read_text()
        assert ".destroy()" in src, key


def test_spotlight_player_cleans_timers():
    """SpotlightPlayer must clear its replay timer on pause/destroy so a
    scripted tour never keeps firing after the shell tears it down."""
    src = (WEB / "spotlight.js").read_text()
    assert "clearTimeout" in src
    assert "window.SpotlightPlayer" in src
    # destroy() must also remove its click listeners, or constructing a second
    # player on the same stage element leaves the old one's handlers live,
    # causing interleaved timers/bubbles on every subsequent click.
    assert "removeEventListener" in src


# Spotlight entry scripts (scripted replays, not live agents). Tasks 4-5 will
# append their rows here.
SPOTLIGHT_CASES = {
    "veronica": WEB / "veronica" / "app.js",
    "assistant": WEB / "assistant" / "app.js",
}


def test_each_spotlight_registers_contract():
    for key, path in SPOTLIGHT_CASES.items():
        src = path.read_text()
        assert "window.SHOWCASE_DEMOS" in src, key
        assert f'"{key}"' in src or f"'{key}'" in src, key
        assert "destroy" in src, key


def test_showcase_call_has_device_controls():
    """Every demo call gets mic/speaker/mute controls, built shared in
    ShowcaseCall so no per-demo module has to reimplement device handling."""
    src = (WEB / "showcase-call.js").read_text()
    for token in ["enumerateDevices", "updateMicrophone", "setSinkId", "aria-pressed"]:
        assert token in src, token


def test_orb_js_contract():
    """CallOrb is a pure UI controller: it renders idle/connecting/live states
    and reacts to prefers-reduced-motion, but never mints tokens or dials."""
    src = (WEB / "orb.js").read_text()
    assert "window.CallOrb" in src
    assert "matchMedia" in src and "prefers-reduced-motion" in src
    assert "cancelAnimationFrame" in src
    assert ".dial(" not in src
    assert "fetch(" not in src


def test_switch_mic_reapplies_mute_state():
    """A mic switch must not silently unmute a muted caller: both the
    updateMicrophone() path and the getUserMedia/replaceTrack fallback path
    in switchMic() have to re-apply this._muted to the active track(s)."""
    src = (WEB / "showcase-call.js").read_text()
    start = src.index("async switchMic(deviceId)")
    end = src.index("switchSpeaker(deviceId)")
    body = src[start:end]
    assert body.count("_reapplyMuteState()") >= 2, (
        "switchMic() must call _reapplyMuteState() on both the "
        "updateMicrophone() success path and the replaceTrack() fallback path"
    )
    # The re-apply must actually reach track.enabled. That now lives in the
    # shared _applyMuteToTracks() helper (which also reports whether it found
    # a track, so a failed mute is never rendered as success) rather than
    # inline in _reapplyMuteState.
    assert "_reapplyMuteState()" in src
    assert "this._applyMuteToTracks(this._muted)" in src
    assert "t.enabled = !muted" in src


def test_orb_resumes_suspended_audio_context():
    """The orb ring must not stay flat when the AudioContext starts
    suspended (browsers commonly do this outside a user gesture) — both
    attachMedia() and the click handler must attempt a resume()."""
    src = (WEB / "orb.js").read_text()
    assert src.count("audioCtx.resume().catch(() => {})") >= 2
    assert "state === 'suspended'" in src


def test_orb_supports_local_stream_refresh():
    """After a mic switch, the 'You' wave lane must be able to re-tap a
    fresh local stream rather than keep analysing the stale one."""
    src = (WEB / "orb.js").read_text()
    assert "updateLocalStream(stream)" in src
    call_src = (WEB / "showcase-call.js").read_text()
    assert "updateLocalStream" in call_src
    assert "bindOrb" in call_src


def test_sidecar_module_opens_and_closes_sse():
    """The sidecar module must open its EventSource in init() and close it
    (alongside the call's destroy()) in destroy(), or a stale subscriber
    would keep piling frames into a torn-down panel after a demo switch."""
    src = (WEB / "sidecar" / "app.js").read_text()
    assert "new EventSource('/api/sidecar/stream')" in src
    start = src.index("destroy()")
    body = src[start:start + 400]
    assert ".destroy()" in body
    assert ".close()" in body
    # The stream also carries the two competitor-alert frame kinds; a demo
    # module that does not name them would let them fall through to
    # 'unknown' and vanish from the panel silently.
    assert "competitor_alert" in src


def test_spotlights_register_replay_and_may_offer_a_real_call():
    """Spotlights are scripted replays first: every one must still mount a
    SpotlightPlayer and tear it down. Batch-2 added a real click-to-call
    stage alongside the replay on assistant/veronica (wired to the shared
    assistant_live agent), so a spotlight MAY also use the shared
    ShowcaseCall abstraction -- but only that shared abstraction, never a
    raw SignalWire client, direct .dial(), or hand-rolled fetch/getElementById
    wiring that bypasses it."""
    for key, path in SPOTLIGHT_CASES.items():
        src = path.read_text()
        assert "SpotlightPlayer" in src, key
        assert "destroy" in src, key
        # Pin the batch-2 real-call feature itself: any real-call wiring
        # must route through the shared ShowcaseCall component.
        assert "ShowcaseCall" in src, key
        # Bare SignalWire client construction or a direct .dial() would
        # bypass ShowcaseCall's shared token/device/hangup handling. The
        # real SDK entry point is the factory call
        # `window.SignalWire.SignalWire({...})` (no `new`), so that's the
        # actual bypass pattern to forbid.
        assert "window.SignalWire.SignalWire(" not in src, key
        assert ".dial(" not in src, key
        # Any real-call wiring must go through the shared ShowcaseCall
        # component, not a hand-rolled fetch/getElementById lookup.
        assert 'fetch("' not in src, key
        assert "document.getElementById('connect-btn')" not in src, key
        assert 'document.getElementById("connect-btn")' not in src, key
