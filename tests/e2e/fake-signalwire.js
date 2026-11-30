/*
 * Stand-in for the SignalWire browser SDK, served by the e2e tests in place
 * of https://cdn.signalwire.com/@signalwire/client (and blackjack's vendored
 * signalwire.js). CI has no network and no SignalWire Space, and the point of
 * these tests is the contract between each hosted UI and its agent: WHAT the
 * page hands to client.dial(), not whether a WebRTC call completes.
 *
 * Shape matches what the apps and /apps/_bridge.js rely on:
 *   window.SignalWire.SignalWire  async factory -> client
 *   client.on/off/emit/dial/disconnect
 *   session.on/off/emit/start/hangup/setInputVolume/self.mute/localStream...
 *
 * Every dial() is recorded, JSON-safe, on window.__dials. Tests drive the
 * agent side through window.__fakeSW (emit a user_event, end the call).
 */
(function () {
  'use strict';
  if (window.__fakeSW) return;

  function Emitter() { this._h = {}; }
  Emitter.prototype.on = function (ev, fn) {
    (this._h[ev] = this._h[ev] || []).push(fn);
    return this;
  };
  Emitter.prototype.once = function (ev, fn) {
    var self = this;
    function w() { self.off(ev, w); return fn.apply(this, arguments); }
    return this.on(ev, w);
  };
  Emitter.prototype.off = function (ev, fn) {
    if (!this._h[ev]) return this;
    this._h[ev] = fn ? this._h[ev].filter(function (f) { return f !== fn; }) : [];
    return this;
  };
  Emitter.prototype.removeAllListeners = function () { this._h = {}; return this; };
  Emitter.prototype.emit = function (ev) {
    var args = Array.prototype.slice.call(arguments, 1);
    (this._h[ev] || []).slice().forEach(function (fn) {
      // Mirror a real emitter: a throwing handler surfaces as an uncaught
      // error (a pageerror in the test) instead of being silently swallowed.
      setTimeout(function () { fn.apply(null, args); }, 0);
    });
    return true;
  };

  var dials = (window.__dials = []);
  var clients = (window.__clients = []);
  var sessions = [];
  var CALL_ID = 'e2e-fake-call-id';

  function snapshot(opts) {
    // JSON-safe record of the dial options. DOM nodes become their id.
    var out = {};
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

  function makeSession(opts) {
    var s = new Emitter();
    s.id = CALL_ID;
    s.callId = CALL_ID;
    s.options = opts;
    s.localStream = makeStream();
    s.remoteStream = makeStream();
    s.peer = { localStream: s.localStream, remoteStream: s.remoteStream };
    s.state = 'new';
    s.self = {
      mute: async function () {}, unmute: async function () {},
      audioMute: async function () {}, audioUnmute: async function () {},
    };
    var noop = async function () {};
    ['audioMute', 'audioUnmute', 'videoMute', 'videoUnmute', 'setInputVolume',
     'setOutputVolume', 'setMicrophoneVolume', 'setSpeakerVolume', 'updateCamera',
     'updateMicrophone', 'updateSpeaker', 'sendDigits', 'deaf', 'undeaf']
      .forEach(function (m) { s[m] = noop; });
    s.start = async function () {
      s.state = 'active';
      var joined = { call_id: CALL_ID, room_session: { id: 'e2e-room', name: 'e2e' },
                     member: { id: 'e2e-member' }, state: 'active' };
      setTimeout(function () {
        s.emit('room.started', joined);
        s.emit('call.joined', joined);
        s.emit('room.joined', joined);
        s.emit('call.state', { state: 'active', call_state: 'active', call_id: CALL_ID });
      }, 20);
      return s;
    };
    s.hangup = async function () {
      if (s.state === 'ended') return;
      s.state = 'ended';
      s.emit('call.state', { state: 'ended', call_state: 'ended', call_id: CALL_ID });
      s.emit('call.ended', { call_id: CALL_ID });
      s.emit('room.left', {});
      s.emit('destroy', {});
    };
    s.leave = s.hangup;
    sessions.push(s);
    return s;
  }

  function makeClient(clientOpts) {
    var c = new Emitter();
    c.__options = { tokenLength: clientOpts && clientOpts.token ? String(clientOpts.token).length : 0 };
    c.dial = async function (opts) {
      dials.push(snapshot.apply(null, arguments));
      return makeSession(opts);
    };
    c.disconnect = async function () {};
    c.online = async function () {};
    c.offline = async function () {};
    c.connect = async function () { return c; };
    clients.push(c);
    return c;
  }

  window.SignalWire = {
    SignalWire: async function SignalWire(opts) { return makeClient(opts); },
    // blackjack falls back to Fabric() when SignalWire() is missing.
    Fabric: async function Fabric(opts) { return makeClient(opts); },
    __fake: true,
  };

  window.__fakeSW = {
    CALL_ID: CALL_ID,
    sessions: function () { return sessions.length; },
    // Deliver a user_event as the agent would. The v4 SDK hands handlers a
    // payload whose `params` is the event body, and apps unwrap it
    // themselves. Delivered on the latest session only: several apps listen
    // on both client and session, and a real call delivers once.
    emitUserEvent: function (body) {
      var s = sessions[sessions.length - 1];
      if (!s) throw new Error('no fake session to emit on');
      s.emit('user_event', { event_type: 'user_event', params: body });
    },
    endCall: function () {
      var s = sessions[sessions.length - 1];
      if (s) s.hangup();
    },
  };
})();
