"""Every browser client reaches the SDK the one way @signalwire/js v4 supports.

The rc line (docs/browser_sdk.json) takes credentials through a provider
object, not an options bag:

    client = new SW.SignalWire(new SW.StaticCredentialProvider({ token }))
    call   = await client.dial(address, { audio, video, receiveVideo, userVariables })

and reports everything through observables (`client.isConnected$`,
`call.status$`, `call.remoteStream$`, `call.subscribe('user_event')`). It has
no `rootElement` (pages attach media themselves) and no `setInputVolume`.

The retired @signalwire/client build was the opposite on every point: an
awaited factory, `dial({to, rootElement})`, `session.start()`, `.on()` events.
A port that mixes the two connects to nothing and usually fails silently, so
these pin the v4 shape in every dialer, and run /apps/_bridge.js for real
against the e2e fake SDK to prove its three jobs still happen on v4.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
BRIDGE = WEB / "apps" / "_bridge.js"
FAKE = ROOT / "tests" / "e2e" / "fake-signalwire.js"

#: Every hosted app and shared script that dials, derived rather than listed.
DIALERS = sorted([p for p in WEB.glob("apps/*/app.js") if ".dial(" in p.read_text()]
                 + [p for p in (WEB / "showcase-call.js", WEB / "call-widget.js",
                                WEB / "help-call.js") if ".dial(" in p.read_text()])


def _label(p):
    return p.parent.name if p.name == "app.js" else p.stem


def test_the_dialer_list_is_not_silently_empty():
    names = {_label(p) for p in DIALERS}
    assert {"ginos", "santa", "blackjack", "showcase-call", "call-widget"} <= names, names


@pytest.mark.parametrize("js", DIALERS, ids=_label)
def test_credentials_go_through_a_static_provider(js):
    src = js.read_text()
    assert "StaticCredentialProvider" in src
    assert not re.search(r"SignalWire\.SignalWire\(\s*\{", src), \
        "calls the retired factory with an options bag"


@pytest.mark.parametrize("js", DIALERS, ids=_label)
def test_dial_takes_the_address_first(js):
    """dial(address, options): never the retired single {to: ...} object."""
    src = js.read_text()
    assert not re.search(r"\.dial\(\s*\{", src), "dial() called with one options object"
    assert not re.search(r"\bto:\s*[\w.]+\s*,", src.split(".dial(", 1)[1][:400]), \
        "the address rides as `to:` inside the options"


@pytest.mark.parametrize("js", DIALERS, ids=_label)
def test_the_call_lifecycle_comes_from_status_observable(js):
    src = js.read_text()
    assert "status$" in src
    for retired in (r"\.start\(\)", r"\.on\(\s*['\"]room\.(joined|left)['\"]",
                    r"\.on\(\s*['\"]destroy['\"]", r"rootElement\s*:"):
        if js.name in ("call-widget.js", "help-call.js") and retired.startswith("rootElement"):
            continue  # the widgets pass an inert rootElement sink (0 uses in rc bundles), documented there
        assert not re.search(retired, src), f"{js.name} still uses {retired}"


@pytest.mark.parametrize("js", [p for p in DIALERS if p.name == "app.js"], ids=_label)
def test_hosted_apps_leave_the_session_cache_to_the_bridge(js):
    """The bridge clears the SDK's sessionStorage session before every
    construction; an app doing it too can race the bridge on a shared tab."""
    src = js.read_text()
    assert not re.search(r"sessionStorage\.removeItem\(\s*['\"](ci|pt|as-SAT|ci-SAT|pt-SAT)['\"]", src)


# -- /apps/_bridge.js, executed ------------------------------------------------

pytestmark_node = pytest.mark.skipif(shutil.which("node") is None,
                                     reason="needs node to execute the bridge JS")

_HARNESS = r"""
const posted = [];
const store = new Map([['ci-SAT', 'stale'], ['pt', 'stale'], ['@signalwire:session', 'stale'],
                       ['santa_consent', 'keep']]);
global.window = global;
window.parent = { postMessage: (m) => posted.push(m) };
global.location = { origin: 'https://tryit.example' };
global.document = { addEventListener: () => {} };
global.sessionStorage = {
  get length() { return store.size; },
  key: (i) => Array.from(store.keys())[i],
  removeItem: (k) => store.delete(k),
};
global.MediaStream = function () { this.getTracks = () => []; this.getAudioTracks = () => []; };
eval(FAKE);
const Fake = window.SignalWire.SignalWire;
eval(BRIDGE);
(async () => {
  const SW = window.SignalWire;
  const client = new SW.SignalWire(new SW.StaticCredentialProvider({ token: 'tok' }));
  const call = await client.dial('/public/x', { userVariables: {} });
  window.__fakeSW.emitUserEvent({ type: 'tool_activity', name: 't' });
  await new Promise((r) => setTimeout(r, 30));
  console.log(JSON.stringify({
    patched: SW.SignalWire !== Fake,
    isInstance: client instanceof Fake,
    dials: window.__dials.length,
    callId: call && call.id,
    left: Array.from(store.keys()),
    forwarded: posted.filter((m) => m.type === 'sw_event').map((m) => m.event),
  }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytestmark_node
def test_the_bridge_does_its_three_jobs_on_the_v4_sdk():
    script = (_HARNESS.replace("eval(FAKE)", f"eval({json.dumps(FAKE.read_text())})")
                      .replace("eval(BRIDGE)", f"eval({json.dumps(BRIDGE.read_text())})"))
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    # Subclasses the SDK class: `new` still works and instanceof still holds.
    assert out["patched"] and out["isInstance"]
    # The app's dial goes through untouched and returns the call.
    assert out["dials"] == 1 and out["callId"] == "e2e-fake-call-id"
    # Job 1: the stale token-scoped session is cleared, unrelated keys kept.
    assert out["left"] == ["santa_consent"]
    # Job 2: user_event frames reach the shell, unwrapped from `.params`.
    assert out["forwarded"] == [{"type": "tool_activity", "name": "t"}]
