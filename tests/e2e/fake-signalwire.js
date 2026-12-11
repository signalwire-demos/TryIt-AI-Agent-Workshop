/*
 * Stand-in for the SignalWire browser SDK (@signalwire/js v4, the 4.0.0-rc
 * line), served by the e2e tests in place of the CDN build. CI has no network
 * and no SignalWire Space, and the point of these tests is the contract
 * between each hosted UI and its agent: WHAT the page hands to client.dial(),
 * not whether a WebRTC call completes.
 *
 * Shape matches what the apps, /apps/_bridge.js and showcase-call.js use:
 *   new SignalWire.SignalWire(new SignalWire.StaticCredentialProvider({token}))
 *   client.isConnected$ / errors$ / warnings$ / dial(address, options) / disconnect()
 *   call.status$ / status / remoteStream$ / localStream$ / localStream / id
 *   call.subscribe('user_event') / self.mute / self.unmute / hangup /
 *   sendDigits / setInputVolume
 *
 * Every dial() is recorded, JSON-safe, on window.__dials as the options with
 * the address under `to`. Tests drive the agent side through window.__fakeSW
 * (emit a user_event, end the call).
 */
(function () {
  'use strict';
  if (window.__fakeSW) return;

  // Minimal BehaviorSubject: replays the current value to new subscribers,
  // accepts a function or an {next, complete} observer, and completes.
  function Subject(initial, replay) {
    this._subs = [];
    this._has = replay;
    this._value = initial;
    this._done = false;
  }
  Subject.prototype.subscribe = function (obs) {
    var o = typeof obs === 'function' ? { next: obs } : (obs || {});
    var self = this;
    this._subs.push(o);
    if (this._has && o.next) setTimeout(function () { o.next(self._value); }, 0);
    if (this._done && o.complete) setTimeout(function () { o.complete(); }, 0);
    return { unsubscribe: function () { self._subs = self._subs.filter(function (x) { return x !== o; }); } };
  };
  Subject.prototype.next = function (v) {
    this._value = v; this._has = true;
    this._subs.slice().forEach(function (o) {
      // Mirror a real stream: a throwing handler surfaces as an uncaught
      // error (a pageerror in the test) instead of being silently swallowed.
      if (o.next) setTimeout(function () { o.next(v); }, 0);
    });
  };
  Subject.prototype.complete = function () {
    if (this._done) return;
    this._done = true;
    this._subs.slice().forEach(function (o) { if (o.complete) setTimeout(function () { o.complete(); }, 0); });
  };

  var dials = (window.__dials = []);
  var clients = (window.__clients = []);
  var calls = [];
  var CALL_ID = 'e2e-fake-call-id';

  function snapshot(address, opts) {
    // JSON-safe record of the dial options. DOM nodes become their id.
    var out = { to: address };
    Object.keys(opts || {}).forEach(function (k) {
      var v = opts[k];
      if (v && typeof v === 'object' && v.nodeType === 1) {
        out[k] = { element: v.tagName.toLowerCase(), id: v.id || null };
      } else if (typeof v === 'function') {
        out[k] = '[function]';
      } else {
        try { out[k] = JSON.parse(JSON.stringify(v)); } catch (e) { out[k] = String(v); }
      }
    });
    out.__argCount = arguments.length;
    return out;
  }

  function makeStream() {
    try { return new MediaStream(); } catch (e) {
      return { getTracks: function () { return []; }, getAudioTracks: function () { return []; },
               getVideoTracks: function () { return []; } };
    }
  }

  function makeCall(address, opts) {
    var status$ = new Subject('new', true);
    var userEvents = new Subject(null, false);
    var local = makeStream();
    var call = {
      id: CALL_ID,
      address: address,
      options: opts,
      status$: status$,
      remoteStream$: new Subject(makeStream(), true),
      localStream$: new Subject(local, true),
      localStream: local,
      get status() { return status$._value; },
      self: {
        localStream: local,
        mute: async function () {}, unmute: async function () {},
      },
      subscribe: function (type) {
        if (type !== 'user_event') return new Subject(null, false);
        return userEvents;
      },
      sendDigits: async function () {},
      setInputVolume: async function () {},
      hangup: async function () {
        if (status$._value === 'disconnected') return;
        status$.next('disconnected');
        status$.complete();
      },
      __userEvents: userEvents,
    };
    calls.push(call);
    setTimeout(function () { status$.next('connecting'); }, 5);
    setTimeout(function () { status$.next('connected'); }, 20);
    return call;
  }

  function StaticCredentialProvider(cred) {
    this.__tokenLength = cred && cred.token ? String(cred.token).length : 0;
  }

  function SignalWire(credentialProvider, clientOptions) {
    this.__options = {
      tokenLength: credentialProvider && credentialProvider.__tokenLength || 0,
      clientOptions: clientOptions || null,
    };
    this.isConnected$ = new Subject(false, true);
    this.errors$ = new Subject(null, false);
    this.warnings$ = new Subject(null, false);
    var self = this;
    setTimeout(function () { self.isConnected$.next(true); }, 5);
    clients.push(this);
  }
  SignalWire.prototype.dial = async function (address, opts) {
    dials.push(snapshot.apply(null, arguments));
    return makeCall(address, opts);
  };
  SignalWire.prototype.disconnect = async function () { this.isConnected$.next(false); };

  window.SignalWire = {
    SignalWire: SignalWire,
    StaticCredentialProvider: StaticCredentialProvider,
    __fake: true,
  };

  window.__fakeSW = {
    CALL_ID: CALL_ID,
    sessions: function () { return calls.length; },
    // Deliver a user_event as the agent would: the v4 SDK hands subscribers
    // a frame whose `params` is the event body, and apps unwrap it themselves.
    emitUserEvent: function (body) {
      var c = calls[calls.length - 1];
      if (!c) throw new Error('no fake call to emit on');
      c.__userEvents.next({ event_type: 'user_event', params: body });
    },
    endCall: function () {
      var c = calls[calls.length - 1];
      if (c) c.hangup();
    },
  };
})();
