// Showcase bridge (appended to each hosted app). Forwards SignalWire
// user_event frames to the parent shell so the tools drawer can render the
// governed tool activity, and clears the SDK's stale session cache before
// every client construction. Additive: it never intercepts or alters the
// app's own event handling.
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
  // resumes it on the next `new SignalWire()`. Hosted apps run in an iframe on
  // the SAME origin as the shell, so they share one sessionStorage with the
  // shell and with every other demo. Once any call has been placed (the
  // workshop widget, a native demo via showcase-call.js, or another hosted
  // app), the cached session is scoped to THAT token -- and the next hosted
  // app to construct a client resumes it and gets rejected on its own address
  // ("resource_not_allowed"), so the call never dials.
  //
  // showcase-call.js and call-widget.js each do this for their own surface.
  // The hosted apps do not, so without this a hosted demo fails to dial after
  // any earlier call in the same tab. Doing it here covers every hosted app
  // at once, without editing the verbatim upstream app code.
  function clearStaleSession() {
    try {
      ['ci-SAT', 'pt-SAT', 'as-SAT', 'ci', 'pt'].forEach((k) => sessionStorage.removeItem(k));
      for (let i = sessionStorage.length - 1; i >= 0; i--) {
        const key = sessionStorage.key(i);
        if (key && (key.indexOf('@signalwire') !== -1 || key.indexOf('signalwire') === 0)) {
          sessionStorage.removeItem(key);
        }
      }
    } catch (e) { /* sessionStorage can throw in locked-down contexts */ }
  }
  // Voice-AI audio default, the half that is not a getUserMedia constraint.
  // The SDK exposes `inputVolume` read-only and takes the value through
  // setInputVolume() once the session exists, so it cannot live in the dial
  // options next to autoGainControl: false the way the apps' own audio blocks
  // do. 125 is a flat +25% so a quiet laptop mic still lands in the ASR
  // pipeline's range; the SDK documents 0-100, so a build that rejects the
  // higher value falls back to unity rather than throwing.
  //
  // Here rather than in ten app.js files for the same reason clearStaleSession
  // is: the hosted apps carry verbatim upstream code, and one wrapper covers
  // every one of them including any added later.
  async function boostInput(session) {
    if (!session || typeof session.setInputVolume !== 'function') return;
    try { await session.setInputVolume({ volume: 125 }); }
    catch (e) {
      try { await session.setInputVolume({ volume: 100 }); } catch (e2) {}
    }
  }

  // The CDN bundle reads `options.token`. An app that hands over a
  // credential-provider callback instead gets `options.token === undefined`,
  // and that fails twice over, silently:
  //
  //   constructor(e){ let t={}; try{ t=decode(e.token,{header:true}) }catch(e){}
  //                   super({...e, host: t?.ch || e.host}) ... }
  //   authenticate(){ ... authentication:{ jwt_token: this.options.token } ... }
  //
  // Decoding undefined throws into a swallowing catch, so there is no `ch`
  // and the socket falls back to the SDK's hardcoded wss://relay.signalwire.com
  // instead of the token's own host; and `jwt_token: undefined` serialises
  // away, so `authentication: {}` goes on the wire. The far end answers
  // "Authentication service failed with status 401 Unauthorized: {}", which
  // reads like a bad token and is actually no token at all.
  //
  // Holy Guacamole is the only app passing a provider; the other dial sites
  // pass a plain token and are unaffected.
  // Resolved here rather than in app.js for the same reason clearStaleSession
  // is: hosted apps carry verbatim upstream code, and one wrapper covers any
  // app that adopts the provider shape later.
  //
  // `authenticate` is left on the options object: a build that does support
  // the provider must still find it, and this one ignores what it cannot use.
  async function withToken(opts) {
    if (!opts || typeof opts !== 'object') return opts;
    if (opts.token || typeof opts.authenticate !== 'function') return opts;
    var cred;
    // A provider that throws must not turn a 401 into an unhandled rejection;
    // fall through and let the SDK fail the way it did before.
    try { cred = await opts.authenticate(); } catch (e) { return opts; }
    var token = cred && (cred.token || cred.jwt_token);
    if (!token) return opts;
    return Object.assign({}, opts, { token: token });
  }

  function wrap(client) {
    if (!client || client.__sw_bridged) return client;
    client.__sw_bridged = true;
    try { client.on('user_event', post); } catch (e) {}
    const origDial = client.dial;
    if (typeof origDial === 'function') {
      client.dial = async function (...args) {
        const session = await origDial.apply(this, args);
        try { session.on('user_event', post); } catch (e) {}
        // Never let the boost reject: a demo that connects at unity gain is
        // fine, a demo whose dial() throws is not.
        try { await boostInput(session); } catch (e) {}
        return session;
      };
    }
    return client;
  }
  const boot = () => {
    if (!(window.SignalWire && typeof window.SignalWire.SignalWire === 'function')) return false;
    const orig = window.SignalWire.SignalWire;
    if (orig.__sw_bridged) return true;
    const patched = async function (...args) {
      clearStaleSession();
      args[0] = await withToken(args[0]);
      return wrap(await orig.apply(this, args));
    };
    patched.__sw_bridged = true;
    window.SignalWire.SignalWire = patched;
    return true;
  };
  if (!boot()) {
    // SDK script may load after this snippet; poll briefly.
    let n = 0; const t = setInterval(() => { if (boot() || ++n > 100) clearInterval(t); }, 100);
  }
})();
