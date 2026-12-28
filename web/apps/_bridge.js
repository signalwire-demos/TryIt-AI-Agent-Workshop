// Showcase bridge (loaded right after the SDK on each hosted app). Forwards
// SignalWire user_event frames to the parent shell so the tools drawer can
// render the governed tool activity, clears the SDK's stale session cache
// before every client construction, and raises mic input on each call.
// Additive: it never intercepts or alters the app's own event handling.
//
// Written for @signalwire/js v4 (the 4.0.0-rc line): the app constructs
// `new SignalWire.SignalWire(new SignalWire.StaticCredentialProvider({token}))`
// and gets a call back from `client.dial(address, options)`, whose events are
// RxJS-style observables (`call.subscribe('user_event')`, `call.status$`).
(function () {
  function post(ev) {
    try { window.parent.postMessage({ type: 'sw_event', event: ev }, location.origin); } catch (e) {}
  }

  // Tell the shell the user clicked inside this demo, so its Event Log panel
  // can shrink back to the FAB. The shell cannot see clicks in here itself:
  // iframe events do not cross into the parent document. Capture phase, so
  // the app's own handlers stopping propagation cannot swallow the signal.
  document.addEventListener('pointerdown', function () {
    try { window.parent.postMessage({ type: 'sw_click' }, location.origin); } catch (e) {}
  }, true);

  // The v4 SDK caches its token-scoped session in sessionStorage and silently
  // resumes it on the next construction. Hosted apps run in an iframe on the
  // SAME origin as the shell, so they share one sessionStorage with the shell
  // and every other demo. A cached session is scoped to an earlier call's
  // token, and resuming it is rejected on this app's own address
  // ("resource_not_allowed"), so the call never dials. call-widget.js and
  // showcase-call.js clear it for their own surfaces; this covers every
  // hosted app, without editing the upstream app code.
  function clearStaleSession() {
    try {
      ['ci-SAT', 'pt-SAT', 'as-SAT', 'ci', 'pt'].forEach(function (k) { sessionStorage.removeItem(k); });
      for (var i = sessionStorage.length - 1; i >= 0; i--) {
        var key = sessionStorage.key(i);
        if (key && (key.indexOf('@signalwire') !== -1 || key.indexOf('signalwire') === 0)) {
          sessionStorage.removeItem(key);
        }
      }
    } catch (e) { /* sessionStorage can throw in locked-down contexts */ }
  }

  // Voice-AI audio default that is not a getUserMedia constraint: a flat +25%
  // so a quiet laptop mic still lands in the ASR pipeline's range. The SDK
  // documents 0-100, so a build that rejects 125 falls back to unity.
  async function boostInput(call) {
    if (!call || typeof call.setInputVolume !== 'function') return;
    try { await call.setInputVolume({ volume: 125 }); }
    catch (e) {
      try { await call.setInputVolume({ volume: 100 }); } catch (e2) {}
    }
  }

  // user_event frames reach the app as {params: {...}} or bare; the shell's
  // drawer has always taken the frame the old client's 'user_event' handler
  // delivered, which is the unwrapped params object.
  function forwardUserEvents(call) {
    if (!call || typeof call.subscribe !== 'function') return;
    try {
      call.subscribe('user_event').subscribe(function (evt) {
        post(evt && evt.params ? evt.params : evt);
      });
    } catch (e) {}
  }

  function bridgeClient(client, origDial) {
    client.dial = async function () {
      var call = await origDial.apply(client, arguments);
      forwardUserEvents(call);
      // Never let the boost reject: a demo that connects at unity gain is
      // fine, a demo whose dial() throws is not. Not awaited, so the app gets
      // its call back without waiting on the mic.
      boostInput(call).catch(function () {});
      return call;
    };
    return client;
  }

  var boot = function () {
    var SW = window.SignalWire;
    if (!(SW && typeof SW.SignalWire === 'function')) return false;
    var Orig = SW.SignalWire;
    if (Orig.__sw_bridged) return true;
    // A subclass keeps `instanceof`, static members and `new` semantics.
    // dial is wrapped per instance because the SDK may define it as an own
    // property rather than on the prototype.
    var Bridged = class extends Orig {
      constructor() {
        clearStaleSession();
        super(...arguments);
        if (typeof this.dial === 'function') bridgeClient(this, this.dial);
      }
    };
    Bridged.__sw_bridged = true;
    SW.SignalWire = Bridged;
    return true;
  };
  if (!boot()) {
    // SDK script may load after this snippet; poll briefly.
    var n = 0; var t = setInterval(function () { if (boot() || ++n > 100) clearInterval(t); }, 100);
  }
})();
