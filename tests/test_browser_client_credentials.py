"""Every browser client must reach the SDK with a token it can actually read.

A client that reaches the SDK without a readable token fails every connect
attempt with

    AuthError: Authentication service failed with status 401 Unauthorized: {}

for anonymous visitors, workshop credentials and the house space alike, even
though the same guest token authenticates fine against
wss://puc.signalwire.com.

On the wire, the SDK then sends:

    url  wss://relay.signalwire.com
    {"method":"signalwire.connect","params":{ ... "authentication":{} }}

Two failures with one cause. The CDN bundle
(cdn.signalwire.com/@signalwire/client, currently @0.0.1) reads
`options.token`:

    constructor(e){ let t={}; try{ t=decode(e.token,{header:true}) }catch(e){}
                    super({...e, host: t?.ch || e.host}) ... }
    authenticate(){ ... authentication:{ jwt_token: this.options.token } ... }

A credential-provider callback instead of a token:

    SignalWire.SignalWire({ authenticate: async () => ({token: currentToken}) })

leaves `options.token` undefined. Decoding the header throws and is swallowed,
leaving no `ch`, so the socket falls back to the hardcoded
wss://relay.signalwire.com; and `jwt_token: undefined` serialises away to an
empty object, so no credential is sent at all. The server's 401 is correct.

Guacamole passes a provider; the other dial sites pass a plain token. The fix
lives in _bridge.js for the reason every other cross-app fix does: hosted apps
carry verbatim upstream code, so one wrapper covers all of them plus any added
later.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"
BRIDGE = WEB / "apps" / "_bridge.js"

#: Every file that constructs an SDK client, derived rather than hand-listed.
CLIENT_SITES = sorted(
    [p for p in [WEB / "call-widget.js", WEB / "showcase-call.js"]
     if "SignalWire.SignalWire(" in p.read_text()]
    + [p for p in WEB.glob("apps/*/app.js")
       if "SignalWire.SignalWire(" in p.read_text()])


def _label(p):
    return p.parent.name if p.name == "app.js" else p.stem


def test_the_client_site_list_is_not_silently_empty():
    """A glob that stopped matching would make everything below vacuous."""
    assert len(CLIENT_SITES) >= 8, [str(p) for p in CLIENT_SITES]
    assert "guacamole" in {_label(p) for p in CLIENT_SITES}


def test_any_app_relying_on_a_credential_provider_loads_the_bridge():
    """The bridge is what turns a provider into a token, so an app using one
    without loading the bridge is back to sending `authentication: {}`.

    Deliberately not asserting that EVERY hosted app loads the bridge:
    pathfinder does not, and does not need to, because it passes a plain
    token and is never dialled directly by a visitor.
    """
    offenders = []
    for app_js in WEB.glob("apps/*/app.js"):
        if "authenticate:" not in app_js.read_text():
            continue
        index = app_js.parent / "index.html"
        if not index.exists() or "_bridge.js" not in index.read_text():
            offenders.append(app_js.parent.name)
    assert offenders == [], (
        f"apps using a credential provider without the bridge: {offenders}")


# ------------------------------------------------- the bridge's resolution

def _js_function(name: str) -> str:
    """Extract one JS function from the bridge by brace matching."""
    src = BRIDGE.read_text()
    start = src.index(f"function {name}")
    # Keep a leading `async`: extracting without it yields a body whose
    # `await` is a syntax error, which looks like a broken implementation.
    if src[:start].rstrip().endswith("async"):
        start = src.rindex("async", 0, start)
    depth, i = 0, src.index("{", start)
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start:j + 1]
    raise AssertionError(f"unbalanced braces extracting {name}")


pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="needs node to execute the bridge JS")


def _run(body: str):
    script = _js_function("withToken") + "\n" + body
    proc = subprocess.run(["node", "-e", script], capture_output=True,
                          text=True, timeout=30)
    assert proc.returncode == 0, f"node failed:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_a_credential_provider_is_resolved_into_a_token():
    """The exact shape guacamole passes."""
    out = _run("""
      const opts = { authenticate: async () => ({ token: 'TOK-123' }) };
      withToken(opts).then(o => console.log(JSON.stringify(
        { token: o.token, stillHasProvider: typeof o.authenticate })));
    """)
    assert out["token"] == "TOK-123"
    # Left in place: a build that prefers the provider must still find it.
    assert out["stillHasProvider"] == "function"


def test_a_plain_token_is_passed_through_untouched():
    """The other eleven sites must not change behaviour."""
    out = _run("""
      const opts = { token: 'PLAIN', logLevel: 'debug' };
      withToken(opts).then(o => console.log(JSON.stringify(o)));
    """)
    assert out == {"token": "PLAIN", "logLevel": "debug"}


def test_an_explicit_token_wins_over_a_provider():
    out = _run("""
      const opts = { token: 'EXPLICIT', authenticate: async () => ({token: 'OTHER'}) };
      withToken(opts).then(o => console.log(JSON.stringify({token: o.token})));
    """)
    assert out["token"] == "EXPLICIT"


def test_a_provider_returning_jwt_token_is_also_accepted():
    out = _run("""
      const opts = { authenticate: async () => ({ jwt_token: 'JWT-9' }) };
      withToken(opts).then(o => console.log(JSON.stringify({token: o.token})));
    """)
    assert out["token"] == "JWT-9"


def test_a_throwing_provider_does_not_break_construction():
    """Degrade to the old behaviour rather than replacing a 401 with a crash."""
    out = _run("""
      const opts = { authenticate: async () => { throw new Error('nope'); } };
      withToken(opts).then(o => console.log(JSON.stringify({token: o.token ?? null})))
                     .catch(e => console.log(JSON.stringify({threw: String(e)})));
    """)
    assert out == {"token": None}


def test_a_provider_returning_nothing_is_survived():
    out = _run("""
      const opts = { authenticate: async () => undefined };
      withToken(opts).then(o => console.log(JSON.stringify({token: o.token ?? null})))
                     .catch(e => console.log(JSON.stringify({threw: String(e)})));
    """)
    assert out == {"token": None}


def test_options_without_credentials_are_returned_unchanged():
    out = _run("""
      withToken({ logLevel: 'warn' }).then(o => console.log(JSON.stringify(o)));
    """)
    assert out == {"logLevel": "warn"}


# --------------------------------------- the shape the served bundle needs
#
# Guacamole was written against a different SDK than the one on
# cdn.signalwire.com/@signalwire/client, and every difference failed silently
# or looked like something else. These assert the shape the served bundle
# actually implements, across every hosted app, so the next demo cannot
# quietly reintroduce any of them.

DIALERS = sorted(p for p in WEB.glob("apps/*/app.js") if ".dial(" in p.read_text())

#: Observables the app code used that this bundle does not define. Verified
#: against the bundle: zero occurrences of each.
ABSENT_OBSERVABLES = ["errors$", "warnings$", "isConnected$", "status$",
                      "remoteStream$"]


def test_the_dialer_list_is_not_silently_empty():
    assert len(DIALERS) >= 8, [str(p) for p in DIALERS]


@pytest.mark.parametrize("app_js", DIALERS, ids=lambda p: p.parent.name)
def test_dial_is_called_with_one_options_object(app_js):
    """`buildOutboundCall(e)` reads e.to / e.audio / e.video / e.rootElement.

    Passing the destination positionally hands it a bare string, so `e.to` is
    undefined and every option is dropped on the floor.
    """
    src = app_js.read_text()
    for m in re.finditer(r"\.dial\(\s*(.)", src):
        assert m.group(1) == "{", (
            f"{app_js.parent.name} dials positionally; the bundle takes a "
            "single options object with `to`")


@pytest.mark.parametrize("app_js", DIALERS, ids=lambda p: p.parent.name)
def test_the_call_is_actually_started(app_js):
    """dial() only builds the call object. start() establishes it, resolving
    on room.subscribed. Guacamole omitted it and never connected."""
    assert ".start()" in app_js.read_text(), (
        f"{app_js.parent.name} never calls start(), so the call is built and "
        "never placed")


@pytest.mark.parametrize("app_js", DIALERS, ids=lambda p: p.parent.name)
def test_no_app_uses_observables_the_bundle_does_not_have(app_js):
    """Each of these threw "Cannot read properties of undefined (reading
    'subscribe')" as soon as the call got far enough to reach it."""
    src = app_js.read_text()
    # Comments explaining the history are fine; live code is not.
    code = "\n".join(l for l in src.splitlines()
                     if not l.lstrip().startswith(("//", "*", "/*")))
    used = [o for o in ABSENT_OBSERVABLES if o in code]
    assert used == [], f"{app_js.parent.name} uses absent observables: {used}"


# ------------------------------------------------------------ wiring check

def test_the_factory_patch_actually_applies_the_resolution():
    """withToken existing is worthless if the patched factory never calls it."""
    src = BRIDGE.read_text()
    patched = re.search(r"const patched\s*=\s*async function[\s\S]{0,400}?\n\s*\};", src)
    assert patched, "could not locate the patched factory in _bridge.js"
    assert "withToken" in patched.group(0), (
        "the patched SignalWire factory does not resolve credentials:\n"
        + patched.group(0))
