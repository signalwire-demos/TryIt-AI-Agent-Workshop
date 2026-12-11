"""Santa's browser code runs on @signalwire/js 4.0.0-rc.5 from the CDN.

Ported from signalwire-demos/santa's v4 web/app.js. What must survive the
move: the age / consent gate before the mic opens, receive-only avatar video
attached from call.remoteStream$, gift-card clicks sent as DTMF with
call.sendDigits, and teardown on any terminal call status (the misuse hang-up
ends the call from the agent side).
"""
import pathlib

APP_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "apps" / "santa"
HTML = (APP_DIR / "index.html").read_text()
JS = (APP_DIR / "app.js").read_text()

SDK_TAG = ('<script src="https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js" '
           'integrity="sha384-R8RdFKLlJyUIOdefTJ/T6O7+QgBKhRkvB6bHJeYyBl64BZH4IyLkiezGj1Qf2GBz" '
           'crossorigin="anonymous"></script>')
BRIDGE_TAG = '<script src="/apps/_bridge.js"></script>'


def test_loads_the_shared_cdn_sdk_then_the_bridge_once():
    assert HTML.count("cdn.signalwire.com/@signalwire/") == 1
    assert HTML.count(BRIDGE_TAG) == 1
    assert HTML.index(SDK_TAG) < HTML.index(BRIDGE_TAG) < HTML.index('src="app.js')


def test_constructs_the_rc_client_at_click_time():
    assert "new SW.SignalWire(new SW.StaticCredentialProvider({ token: currentToken }))" in JS
    assert "isConnected$" in JS
    assert "client.dial(currentDestination, {" in JS
    assert "userVariables: {" in JS


def test_avatar_video_comes_from_remote_stream():
    assert "call.remoteStream$.subscribe(stream => attachRemoteStream(stream))" in JS
    assert "remoteVideoEl.srcObject = stream" in JS
    assert "receiveVideo: true" in JS and "video: false" in JS


def test_gift_card_click_sends_dtmf():
    assert "call.sendDigits(String(optionNumber))" in JS


def test_terminal_status_tears_down():
    for status in ("'disconnected'", "'failed'", "'destroyed'"):
        assert status in JS
    assert "complete: () => disconnect()" in JS


def test_mute_uses_call_self():
    assert "call.self.mute()" in JS and "call.self.unmute()" in JS


def test_dial_turns_agc_off_by_default():
    assert "autoGainControl: false" in JS.split("let audioSettings")[1].split("};")[0]
    assert "audio: audioSettings," not in JS


def test_no_old_client_api_left():
    for gone in ("SignalWire.SignalWire({", "Fabric(", "roomSession", "room.joined",
                 "room.left", "session.start", "@signalwire/client", "/get_token",
                 "rootElement", "negotiateVideo", "setInputVolume"):
        assert gone not in JS and gone not in HTML, gone
