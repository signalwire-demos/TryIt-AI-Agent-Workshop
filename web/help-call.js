/* Workshop help call widget for /staging: window.HelpCall.start / end / setMuted.
   Styles: /static/help-call.css. Every class here is hcw-prefixed so it never meets tryit's own call overlay.

   HelpCall.start({ mode: "audio" | "video", step, rootElement, onState })
   - "video" runs in a modal this file renders into document.body, so it stays in one fixed
     place for the whole call. On end or error the modal shows the final status for about
     1.5 s, then closes and returns focus to the control that started it.
   - "audio" (the Voice pill) is INLINE: no modal, no poster. Once connected it renders the
     live row into rootElement (which gets the class hcw-inline): HELP and YOU level bars, a
     round mute toggle, and MIC and SPEAKER pills. The page owns the button and calls
     HelpCall.end(); the row is removed on end or error, with no delay and no focus change.
   Tokens: GET /api/relay/config?route=help (voice) or ?route=help-video (video) ->
   {token, destination}. A 503 {"error": ...} (offline version) is shown as that text.
   userVariables on the dial: {showcase_session_id, step, channel}; showcase_session_id is
   window.SHOWCASE_SESSION_ID, the same value the page's voice orb sends.
   One live call at a time: starting either mode hangs up whatever is live.

   onState(name, message) is called with "starting", "in-call", "ended", or "error"
   (message = what to show).

   Hard-won parts kept from the earlier build:
   - rc.2 defaults receiveVideo to false, which negotiates `sendonly`: no avatar. Keep
     receiveVideo: true.
   - The remote MediaStream rc.2 hands back is audio only. Video is taken from the peer
     connection's receivers and may arrive after connect, so keep listening for "track".
   - Audio plays through our own always-unmuted sink so it never depends on how the SDK
     mutes its own element.
   - The SDK resumes a cached session from sessionStorage, which a fresh per-dial guest
     token then fails ("resource_not_allowed"). Clear that cache before every client.
   - A first dial can time out racing address publication: retry once with a fresh client.
   - Hang up on end(), on pagehide, on connect errors, and after 10 minutes. */
(function (global) {
  "use strict";

  // Pinned: moving it needs a live call, and a green test suite alone is not enough.
  var SDK_URL = "https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js";
  // Subresource integrity: the browser refuses the file if its bytes change.
  var SDK_SRI = "sha384-R8RdFKLlJyUIOdefTJ/T6O7+QgBKhRkvB6bHJeYyBl64BZH4IyLkiezGj1Qf2GBz";
  var AUTO_HANGUP_MS = 10 * 60 * 1000;
  var DIAL_RETRY_DELAY_MS = 1500;
  var SDK_RETRY_DELAY_MS = 1000;
  var CONNECT_TIMEOUT_MS = 30 * 1000; // no connected call by then: give up and hang up
  var CLOSE_DELAY_MS = 1500; // how long the final status stays up after a call ends

  // The avatar is receive-only and vision is off, so no camera is requested. In rc.2 a
  // local video track makes the leg send video (and prompts for the camera); receiveVideo
  // alone gives `recvonly`. Flip to true only when the agent's vision is enabled.
  var SEND_CAMERA = false;

  var sdkPromise = null;
  var current = null; // the one live call, if any
  var lingering = null; // an ended call whose modal is still showing its final status

  function injectScript() {
    return new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = SDK_URL;
      s.integrity = SDK_SRI;
      s.crossOrigin = "anonymous";
      s.onload = function () {
        if (global.SignalWire && global.SignalWire.SignalWire) resolve(global.SignalWire);
        else { s.remove(); reject(new Error("SignalWire SDK loaded but is missing SignalWire.SignalWire")); }
      };
      s.onerror = function () { s.remove(); reject(new Error("Could not load the call library.")); };
      document.head.appendChild(s);
    });
  }

  // One fresh <script> retry after a pause: the CDN fetch has failed once in real Chrome
  // and succeeded right after.
  function loadSDK() {
    if (global.SignalWire && global.SignalWire.SignalWire) return Promise.resolve(global.SignalWire);
    if (sdkPromise) return sdkPromise;
    sdkPromise = injectScript().catch(function () {
      return new Promise(function (r) { setTimeout(r, SDK_RETRY_DELAY_MS); }).then(injectScript);
    }).catch(function (e) { sdkPromise = null; throw e; });
    return sdkPromise;
  }

  function clearSATCache() {
    try {
      ["ci", "pt", "as-SAT"].forEach(function (k) { sessionStorage.removeItem(k); });
      for (var i = sessionStorage.length - 1; i >= 0; i--) {
        var key = sessionStorage.key(i);
        if (key && (key.indexOf("@signalwire") !== -1 || key.indexOf("signalwire") === 0)) {
          sessionStorage.removeItem(key);
        }
      }
    } catch (_) { /* sessionStorage can throw in locked-down contexts */ }
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function isTransientDialError(e) {
    if (!e) return false;
    return /timeout/i.test((e.name || "") + " " + (e.message || "") + " " + String(e));
  }

  // ---- Teardown -----------------------------------------------------------

  // Release everything a dial created. Safe to call at any point, any number of times.
  function release(s) {
    try { cancelAnimationFrame(s.raf); } catch (_) {}
    s.raf = 0;
    try { s.call && s.call.hangup(); } catch (_) {}
    try { s.client && s.client.disconnect(); } catch (_) {}
    try { s.audioCtx && s.audioCtx.close(); } catch (_) {}
    if (s.audioEl) {
      try { s.audioEl.pause(); s.audioEl.srcObject = null; s.audioEl.remove(); } catch (_) {}
    }
    if (s.video) { try { s.video.pause(); s.video.srcObject = null; s.video.hidden = true; } catch (_) {} }
    if (s.orbCanvas) { try { s.orbCanvas.getContext("2d").clearRect(0, 0, s.orbCanvas.width, s.orbCanvas.height); } catch (_) {} }
    s.sink.textContent = "";
    s.micSel.textContent = ""; s.spkSel.textContent = "";
    s.micLabel.hidden = true; s.spkLabel.hidden = true;
    if (s.trackListener && s.pc) { try { s.pc.removeEventListener("track", s.trackListener); } catch (_) {} }
    s.pc = null;
    s.call = null; s.client = null; s.audioEl = null; s.trackListener = null;
    s.audioCtx = null; s.remoteAnalyser = null; s.micAnalyser = null; s.connected = false;
  }

  // The 10-minute cap and the connect timeout live from the start of the attempt, across the
  // internal retry, and end with the call (finish or pagehide).
  function clearTimers(s) {
    if (s.timer) { clearTimeout(s.timer); s.timer = 0; }
    if (s.connectTimer) { clearTimeout(s.connectTimer); s.connectTimer = 0; }
  }

  function setStatus(s, msg, isErr) {
    s.status.textContent = msg || "";
    s.status.classList.toggle("is-err", !!isErr);
  }

  // ---- Modal --------------------------------------------------------------

  function focusables(s) {
    var list = [s.micSel, s.spkSel, s.muteBtn, s.endBtn];
    return list.filter(function (n) {
      return !n.disabled && !(n.parentNode && n.parentNode.hidden);
    });
  }

  function trapTab(s, ev) {
    var list = focusables(s);
    if (!list.length) { ev.preventDefault(); s.card.focus(); return; }
    var first = list[0], last = list[list.length - 1], active = document.activeElement;
    if (ev.shiftKey && (active === first || active === s.card)) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && active === last) { ev.preventDefault(); first.focus(); }
    else if (list.indexOf(active) === -1) { ev.preventDefault(); first.focus(); }
  }

  function unbindKeys(s) {
    if (s.onKeydown) { document.removeEventListener("keydown", s.onKeydown, true); s.onKeydown = null; }
  }

  // Remove the modal for good and hand focus back to whatever started the call.
  function closeModal(s) {
    if (s.closed) return;
    s.closed = true;
    if (s.closeTimer) { clearTimeout(s.closeTimer); s.closeTimer = 0; }
    unbindKeys(s);
    s.modal.remove();
    if (s.inline) { s.root.classList.remove("hcw-inline"); return; }
    document.body.classList.remove("hcw-modal-open");
    if (lingering === s) lingering = null;
    var back = s.lastFocus;
    s.lastFocus = null;
    if (back && typeof back.focus === "function" && back.isConnected !== false) {
      try { back.focus({ preventScroll: true }); } catch (_) { try { back.focus(); } catch (__) {} }
    }
  }

  // Report to the page, which must never be left on "Connecting": each failure path ends
  // here, and a call reports its end state at most once.
  function finish(s, name, message) {
    if (s.done) return;
    s.done = true;
    var wasLive = current === s;
    s.gen++;
    clearTimers(s);
    release(s);
    if (current === s) current = null;
    if (s.inline) { // the page owns the button and focus: take the row away
      closeModal(s);
      if (wasLive || name === "error") { try { s.onState(name, message); } catch (_) {} }
      return;
    }
    setStatus(s, name === "error" ? message : "Call ended", name === "error");
    s.muteBtn.disabled = true; s.endBtn.disabled = true;
    unbindKeys(s);
    try { s.card.focus(); } catch (_) {}
    lingering = s;
    s.closeTimer = setTimeout(function () { closeModal(s); }, CLOSE_DELAY_MS);
    if (wasLive || name === "error") { try { s.onState(name, message); } catch (_) {} }
  }

  // ---- Media --------------------------------------------------------------

  function attachRemote(s, call) {
    var remote = call.remoteStream || (call.peer && call.peer.remoteStream) || null;
    s.remote = remote;
    if (remote && !s.audioEl) {
      var a = document.createElement("audio");
      a.autoplay = true;
      a.setAttribute("playsinline", "");
      a.style.display = "none";
      a.muted = false;
      a.srcObject = remote;
      document.body.appendChild(a);
      a.play().catch(function () {});
      s.audioEl = a;
    }
    var pc = call.peer && call.peer.instance;
    if (!s.video || !pc || typeof pc.getReceivers !== "function") return;
    s.pc = pc;
    var attach = function () {
      var tracks = pc.getReceivers().map(function (r) { return r.track; })
        .filter(function (t) { return t && t.kind === "video"; });
      if (!tracks.length) return;
      var cur = s.video.srcObject;
      if (cur && cur.getVideoTracks && cur.getVideoTracks().length) return;
      s.video.srcObject = new MediaStream(tracks);
      s.video.muted = true; // audio rides the sink above; unmuting here would double it
      s.video.hidden = false;
      s.video.play().catch(function () {});
    };
    attach();
    if (!s.trackListener) {
      s.trackListener = attach;
      pc.addEventListener("track", attach);
    }
  }

  function audioTracks(s) {
    var call = s.call;
    if (!call) return [];
    var streams = [call.localStream, call.peer && call.peer.localStream];
    for (var i = 0; i < streams.length; i++) {
      if (streams[i]) {
        var t = streams[i].getAudioTracks();
        if (t.length) return t;
      }
    }
    var pc = call.peer && call.peer.instance;
    if (pc && typeof pc.getSenders === "function") {
      return pc.getSenders().filter(function (x) { return x.track && x.track.kind === "audio"; })
        .map(function (x) { return x.track; });
    }
    return [];
  }

  function applyMute(s, muted) {
    var tracks = audioTracks(s);
    if (!tracks.length) return false;
    tracks.forEach(function (t) { t.enabled = !muted; });
    s.muted = muted;
    if (s.inline) {
      var word = muted ? "Unmute microphone" : "Mute microphone";
      s.muteBtn.setAttribute("aria-label", word);
      s.muteBtn.setAttribute("title", word);
    } else {
      s.muteBtn.textContent = muted ? "Unmute" : "Mute";
    }
    s.muteBtn.setAttribute("aria-pressed", String(muted));
    s.muteBtn.classList.toggle("is-muted", muted);
    if (s.connected) setStatus(s, muted ? "Microphone muted" : "In call", false);
    return true;
  }

  // ---- Level meters and devices -------------------------------------------

  function drawMeter(canvas, analyser, color) {
    var g = canvas.getContext && canvas.getContext("2d");
    if (!g) return;
    var W = canvas.width, H = canvas.height, level = 0;
    g.clearRect(0, 0, W, H);
    if (analyser) {
      var data = new Uint8Array(analyser.frequencyBinCount);
      analyser.getByteFrequencyData(data);
      var sum = 0;
      for (var i = 1; i < 17 && i < data.length; i++) sum += data[i];
      level = Math.min(1, (sum / 16) / 160);
    }
    g.fillStyle = color;
    g.globalAlpha = 0.4 + level * 0.6;
    g.fillRect(0, 0, Math.max(2, level * W), H);
    g.globalAlpha = 1;
  }

  // Inline row: five rounded bars, centre-weighted (ported from the earlier call bar).
  function drawBars(canvas, analyser, color) {
    var g = canvas.getContext && canvas.getContext("2d");
    if (!g) return;
    var W = canvas.width, H = canvas.height, BARS = 5, bw = 8, gap = (W - BARS * bw) / (BARS + 1);
    var bands = [0, 0, 0, 0, 0];
    g.clearRect(0, 0, W, H);
    if (analyser) {
      var data = new Uint8Array(analyser.frequencyBinCount);
      analyser.getByteFrequencyData(data);
      for (var b = 0; b < BARS; b++) {
        var sum = 0;
        for (var i = 1 + b * 3; i < 4 + b * 3; i++) sum += data[i] || 0;
        bands[b] = Math.min(1, (sum / 3) / 160);
      }
      bands = [bands[3], bands[1], bands[0], bands[2], bands[4]];
    }
    g.fillStyle = color;
    for (var k = 0; k < BARS; k++) {
      var h = Math.max(4, bands[k] * (H - 8));
      g.globalAlpha = 0.35 + bands[k] * 0.65;
      g.beginPath();
      if (g.roundRect) g.roundRect(gap + k * (bw + gap), (H - h) / 2, bw, h, 4);
      else g.rect(gap + k * (bw + gap), (H - h) / 2, bw, h);
      g.fill();
    }
    g.globalAlpha = 1;
  }

  function voiceLevel(analyser) {
    if (!analyser) return 0;
    var data = new Uint8Array(analyser.frequencyBinCount);
    analyser.getByteFrequencyData(data);
    var sum = 0;
    for (var i = 2; i < 40; i++) sum += data[i] || 0;
    return Math.min(1, (sum / 38) / 140);
  }

  // The remote-voice ring drawn on the page's orb canvas.
  function drawRing(s, vol) {
    var g = s.orbCanvas.getContext && s.orbCanvas.getContext("2d");
    if (!g) return;
    var W = s.orbCanvas.width, C = W / 2, base = W * 0.3, t = Date.now() / 1000, PTS = 72;
    g.clearRect(0, 0, W, W);
    g.beginPath();
    for (var i = 0; i <= PTS; i++) {
      var th = (i / PTS) * Math.PI * 2;
      var wob = Math.sin(th * 3 + t * 2.1) * 0.35 + Math.sin(th * 5 - t * 1.7) * 0.3 + Math.sin(th * 8 + t * 3.3) * 0.2;
      var r = base * (1 + 0.03 * Math.sin(t * 1.4) + vol * 0.38 * wob);
      if (i === 0) g.moveTo(C + Math.cos(th) * r, C + Math.sin(th) * r);
      else g.lineTo(C + Math.cos(th) * r, C + Math.sin(th) * r);
    }
    g.closePath();
    g.lineWidth = 2.4;
    g.strokeStyle = "#F72A72";
    g.shadowColor = "rgba(247, 42, 114, 0.25)";
    g.shadowBlur = 14 + vol * 26;
    g.stroke();
  }

  function drawMeters(s) {
    if (s.done || s.closed) { s.raf = 0; return; }
    if (s.inline) {
      drawBars(s.remoteMeter, s.remoteAnalyser, "#F72A72"); // SignalWire side: fuchsia data color
      drawBars(s.micMeter, s.micAnalyser, "#a0a0aa"); // attendee side: neutral
    } else {
      drawMeter(s.remoteMeter, s.remoteAnalyser, "#F72A72");
      drawMeter(s.micMeter, s.micAnalyser, "#a0a0aa");
    }
    if (s.orbCanvas || s.onLevels) {
      s.vol = (s.vol || 0) * 0.7 + voiceLevel(s.remoteAnalyser) * 0.3;
      if (s.orbCanvas) drawRing(s, s.vol);
      if (s.onLevels) { try { s.onLevels({ remote: s.vol, mic: voiceLevel(s.micAnalyser) }); } catch (_) {} }
    }
    s.raf = requestAnimationFrame(function () { drawMeters(s); });
  }

  function analyserFor(s, stream) {
    var a = s.audioCtx.createAnalyser();
    a.fftSize = 256;
    s.audioCtx.createMediaStreamSource(stream).connect(a);
    return a;
  }

  function startMeters(s) {
    var reduced = global.matchMedia && global.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var Ctx = global.AudioContext || global.webkitAudioContext;
    if (reduced || !Ctx) return;
    try {
      s.audioCtx = new Ctx();
      if (s.remote) s.remoteAnalyser = analyserFor(s, s.remote);
      var mic = audioTracks(s);
      if (mic.length) s.micAnalyser = analyserFor(s, new MediaStream(mic));
      if (!s.raf) drawMeters(s);
    } catch (_) { /* meters are decoration */ }
  }

  // Fill the MIC and SPEAKER selects. Labels exist only after mic permission, so this runs
  // once connected. SPEAKER stays hidden where the browser has no setSinkId.
  async function populateDevices(s) {
    var devices = [];
    try { devices = await navigator.mediaDevices.enumerateDevices(); } catch (_) { return; }
    if (s.done) return;
    var fill = function (sel, label, list, fallback) {
      sel.textContent = "";
      list.forEach(function (d, i) {
        var o = document.createElement("option");
        o.value = d.deviceId;
        o.textContent = d.label || (fallback + " " + (i + 1));
        sel.appendChild(o);
      });
      label.hidden = false;
    };
    var mics = devices.filter(function (d) { return d.kind === "audioinput" && d.deviceId; });
    if (mics.length) fill(s.micSel, s.micLabel, mics, "Microphone");
    var spk = devices.filter(function (d) { return d.kind === "audiooutput" && d.deviceId; });
    if (spk.length && s.audioEl && typeof s.audioEl.setSinkId === "function") fill(s.spkSel, s.spkLabel, spk, "Speaker");
  }

  async function switchMic(s, deviceId) {
    var call = s.call, gen = s.gen;
    if (!call) return;
    try {
      if (typeof call.updateMicrophone === "function") {
        await call.updateMicrophone({ deviceId: { exact: deviceId } });
      } else {
        var pc = call.peer && call.peer.instance;
        if (!(pc && typeof pc.getSenders === "function")) throw new Error("no peer connection");
        var media = await navigator.mediaDevices.getUserMedia({ audio: { deviceId: { exact: deviceId } } });
        if (gen !== s.gen) { media.getTracks().forEach(function (x) { x.stop(); }); return; }
        var sender = pc.getSenders().find(function (x) { return x.track && x.track.kind === "audio"; });
        if (!sender) throw new Error("no audio sender");
        var old = sender.track;
        await sender.replaceTrack(media.getAudioTracks()[0]);
        if (old) { try { old.stop(); } catch (_) {} }
      }
      if (gen !== s.gen) return;
      if (s.audioCtx && s.micAnalyser) { try { s.micAnalyser = analyserFor(s, new MediaStream(audioTracks(s))); } catch (_) {} }
      if (s.muted) applyMute(s, true); // a new track is enabled by default
    } catch (_) {
      setStatus(s, "Could not switch microphone.", true);
    }
  }

  // ---- Call ---------------------------------------------------------------

  async function fetchToken(mode) {
    var res = await fetch("/api/relay/config?route=" + (mode === "video" ? "help-video" : "help"),
      { credentials: "same-origin" });
    var body = null;
    try { body = await res.json(); } catch (_) {}
    if (!res.ok) {
      var msg = res.status === 429 ? "Too many call attempts. Try again in a minute."
        : res.status === 503 ? (body && typeof body.error === "string" && body.error) || "Calls are not available right now."
        : "Could not start the call.";
      throw new Error(msg);
    }
    if (!body || !body.token || !body.destination) throw new Error("Could not start the call.");
    return body;
  }

  function labelled(text, cls, control, attr) {
    var wrap = el("label", "hcw-dev");
    wrap.hidden = true;
    wrap.setAttribute("data-dev", attr);
    wrap.appendChild(el("span", null, text + " "));
    control.className = cls;
    control.setAttribute("aria-label", text.charAt(0) + text.slice(1).toLowerCase());
    wrap.appendChild(control);
    return wrap;
  }

  function canvas(kind) {
    var c = document.createElement("canvas");
    c.className = "hcw-meter";
    c.width = 60; c.height = 14;
    c.setAttribute("data-meter", kind);
    c.setAttribute("aria-hidden", "true");
    return c;
  }

  var MIC_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"></path><path d="M19 10v2a7 7 0 0 1-14 0v-2"></path><line x1="12" y1="19" x2="12" y2="23"></line></svg>';
  var MIC_OFF_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 9.34V4a3 3 0 0 0-5.94-.6"></path><path d="M9 9v3a3 3 0 0 0 5.12 2.12"></path><path d="M19 10v2a7 7 0 0 1-.11 1.23"></path><path d="M5 10v2a7 7 0 0 0 10.7 5.95"></path><line x1="12" y1="19" x2="12" y2="23"></line><line x1="2" y1="2" x2="22" y2="22"></line></svg>';
  var SPEAKER_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path><path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path></svg>';

  function icon(cls, svg) { // svg is one of the constants above, never caller text
    var n = el("span", cls);
    n.setAttribute("aria-hidden", "true");
    n.innerHTML = svg;
    return n;
  }

  function lane(label, kind) {
    var wrap = el("span", "hcw-lane");
    wrap.appendChild(el("span", "hcw-lane-label", label));
    var c = document.createElement("canvas");
    c.className = "hcw-wave";
    c.width = 128; c.height = 56; // drawn at 2x, shown at 64x28
    c.setAttribute("data-wave", kind);
    c.setAttribute("aria-hidden", "true");
    wrap.appendChild(c);
    return { wrap: wrap, canvas: c };
  }

  function pill(iconSvg, kind, name) {
    var wrap = el("span", "hcw-pill");
    wrap.hidden = true;
    wrap.setAttribute("data-dev", kind);
    wrap.appendChild(icon("hcw-pill-icon", iconSvg));
    var sel = document.createElement("select");
    sel.className = "hcw-select";
    sel.setAttribute("aria-label", name);
    wrap.appendChild(sel);
    return { wrap: wrap, select: sel };
  }

  // Inline live row: [HELP ||||] [YOU ||||]   (mic) [mic v] [speaker v].
  // Hidden until the call connects, so nothing jumps while the page's button says Connecting.
  function buildInline(opts, onState) {
    var root = opts.rootElement || document.body;
    root.classList.add("hcw-inline");
    var box = el("div", "hcw-callbar");
    box.hidden = true;
    var remote = lane("Help", "remote"), mic = lane("You", "mic");
    var devices = el("span", "hcw-devices");
    var muteBtn = el("button", "hcw-mute-toggle");
    muteBtn.type = "button";
    muteBtn.setAttribute("aria-pressed", "false");
    muteBtn.setAttribute("aria-label", "Mute microphone");
    muteBtn.setAttribute("title", "Mute microphone");
    muteBtn.appendChild(icon("hcw-mute-on", MIC_SVG));
    muteBtn.appendChild(icon("hcw-mute-off", MIC_OFF_SVG));
    var micPill = pill(MIC_SVG, "mic", "Microphone"), spkPill = pill(SPEAKER_SVG, "spk", "Speaker");
    devices.appendChild(muteBtn); devices.appendChild(micPill.wrap); devices.appendChild(spkPill.wrap);
    var sink = el("div", "hcw-sdk-sink");
    sink.setAttribute("aria-hidden", "true");
    box.appendChild(remote.wrap); box.appendChild(mic.wrap); box.appendChild(devices); box.appendChild(sink);
    root.appendChild(box);
    var s = { inline: true, root: root, modal: box, box: box, status: el("span"), muteBtn: muteBtn,
      micSel: micPill.select, spkSel: spkPill.select, micLabel: micPill.wrap, spkLabel: spkPill.wrap,
      sink: sink, remoteMeter: remote.canvas, micMeter: mic.canvas, orbCanvas: opts.orbCanvas || null,
      onLevels: typeof opts.onLevels === "function" ? opts.onLevels : null, vol: 0, video: null,
      onState: onState, gen: 0, call: null, client: null, audioEl: null, timer: 0, muted: false,
      trackListener: null, raf: 0, closeTimer: 0, remote: null, onKeydown: null };
    muteBtn.addEventListener("click", function () { applyMute(s, !s.muted); });
    s.micSel.addEventListener("change", function () { switchMic(s, s.micSel.value); });
    s.spkSel.addEventListener("change", function () {
      if (s.audioEl && typeof s.audioEl.setSinkId === "function") s.audioEl.setSinkId(s.spkSel.value).catch(function () {});
    });
    return s;
  }

  // The whole call UI. Rendered once per start() and kept until the call has ended and its
  // final status has been shown, so the user sees one fixed place for the whole call.
  function build(opts, onState) {
    var modal = el("div", "hcw-modal");
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "hcw-title");
    var card = el("div", "hcw-modal-card");
    card.tabIndex = -1;

    var head = el("div", "hcw-modal-head");
    var titleEl = el("span", "hcw-modal-title", "Workshop help");
    titleEl.id = "hcw-title";
    var status = el("span", "hcw-modal-status", "Connecting\u2026");
    status.setAttribute("role", "status");
    head.appendChild(titleEl); head.appendChild(status);

    // 16:9 stage: the poster shows until the <video> has a track, then the video covers it.
    var stage = el("div", "hcw-stage");
    var frame = el("div", "hcw-video");
    var poster = el("div", "hcw-poster");
    poster.appendChild(el("span", "hcw-poster-mark", "?"));
    poster.appendChild(el("span", "hcw-poster-name", "Workshop help"));
    frame.appendChild(poster);
    var video = document.createElement("video");
    video.autoplay = true;
    video.muted = true; // audio rides the independent sink
    video.hidden = true;
    video.setAttribute("playsinline", "");
    video.setAttribute("aria-label", "Workshop help");
    frame.appendChild(video);
    stage.appendChild(frame);

    var bar = el("div", "hcw-bar");
    var meters = el("span", "hcw-meters");
    var remoteMeter = canvas("remote"), micMeter = canvas("mic");
    meters.appendChild(el("span", "hcw-meter-label", "HELP"));
    meters.appendChild(remoteMeter);
    meters.appendChild(el("span", "hcw-meter-label", "YOU"));
    meters.appendChild(micMeter);
    var micSel = document.createElement("select");
    var spkSel = document.createElement("select");
    var micLabel = labelled("MIC", "hcw-mic", micSel, "mic");
    var spkLabel = labelled("SPEAKER", "hcw-spk", spkSel, "spk");
    var muteBtn = el("button", "hcw-mute", "Mute");
    muteBtn.type = "button";
    muteBtn.setAttribute("aria-pressed", "false");
    var endBtn = el("button", "hcw-end", "End call");
    endBtn.type = "button";
    bar.appendChild(meters); bar.appendChild(micLabel); bar.appendChild(spkLabel);
    bar.appendChild(muteBtn); bar.appendChild(endBtn);

    var sink = el("div", "hcw-sdk-sink"); // the SDK renders here, out of sight
    sink.setAttribute("aria-hidden", "true");
    card.appendChild(head); card.appendChild(stage); card.appendChild(bar); card.appendChild(sink);
    modal.appendChild(card);
    // The page zooms body to 0.8 on wide screens; the modal's vw/vh caps divide by this.
    var zoom = 1;
    try { zoom = parseFloat(getComputedStyle(document.body).zoom) || 1; } catch (_) {}
    modal.style.setProperty("--hcw-z", String(zoom));
    document.body.appendChild(modal);
    document.body.classList.add("hcw-modal-open");

    var s = { modal: modal, card: card, video: video, status: status, muteBtn: muteBtn, endBtn: endBtn,
      micSel: micSel, spkSel: spkSel, micLabel: micLabel, spkLabel: spkLabel, sink: sink,
      remoteMeter: remoteMeter, micMeter: micMeter, onState: onState,
      lastFocus: document.activeElement, gen: 0, call: null, client: null, audioEl: null, timer: 0,
      muted: false, trackListener: null, raf: 0, closeTimer: 0, remote: null };
    muteBtn.addEventListener("click", function () {
      if (!applyMute(s, !s.muted)) setStatus(s, "Could not change the microphone.", true);
    });
    endBtn.addEventListener("click", function () { end(); });
    micSel.addEventListener("change", function () { switchMic(s, micSel.value); });
    spkSel.addEventListener("change", function () {
      if (s.audioEl && typeof s.audioEl.setSinkId === "function") {
        s.audioEl.setSinkId(spkSel.value).catch(function () { setStatus(s, "Could not switch speaker.", true); });
      }
    });
    // Esc ends the call (visibly, through the same path as End call): the modal must never
    // be dismissable into a state where a call is live with no visible way to hang it up.
    s.onKeydown = function (ev) {
      if (ev.key === "Escape") { ev.preventDefault(); end(); return; }
      if (ev.key === "Tab") trapTab(s, ev);
    };
    document.addEventListener("keydown", s.onKeydown, true);
    try { endBtn.focus({ preventScroll: true }); } catch (_) { endBtn.focus(); }
    return s;
  }

  async function run(mode, opts, internal) {
    var isRetry = !!(internal && internal.isRetry); // the one internal retry never retries again
    opts = opts || {};
    var onState = typeof opts.onState === "function" ? opts.onState : function () {};
    // Hang up any previous call before dialing a new one: an orphan keeps billing.
    var s = internal && internal.reuse;
    if (!s) {
      if (current) finish(current, "ended");
      if (lingering) closeModal(lingering); // one modal at a time
      s = mode === "video" ? build(opts, onState) : buildInline(opts, onState);
      current = s;
      onState("starting");
      s.timer = setTimeout(function () { finish(s, "ended"); }, AUTO_HANGUP_MS);
      s.connectTimer = setTimeout(function () {
        if (!s.connected) finish(s, "error", "Couldn't connect. Try again.");
      }, CONNECT_TIMEOUT_MS);
    }
    var isVideo = mode === "video";
    var myGen = ++s.gen;
    var stale = function () { return myGen !== s.gen; };

    var client = null, call = null;
    var teardownLocals = function () {
      try { call && call.hangup(); } catch (_) {}
      try { client && client.disconnect(); } catch (_) {}
    };

    try {
      var cfg = await fetchToken(mode);
      if (stale()) return;
      var SW = await loadSDK();
      if (stale()) return;
      clearSATCache();
      client = new SW.SignalWire(new SW.StaticCredentialProvider({ token: cfg.token }), { logLevel: "warn" });
      if (stale()) { teardownLocals(); return; }

      call = await client.dial(cfg.destination, {
        rootElement: s.sink,
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: false },
        video: isVideo && SEND_CAMERA,
        // The rc line defaults this to false, which negotiates sendonly video: no avatar.
        receiveVideo: isVideo,
        // Inert on @signalwire/js rc.2/rc.5 (a retired @signalwire/client option); kept alongside.
        negotiateVideo: isVideo,
        userVariables: { showcase_session_id: global.SHOWCASE_SESSION_ID, step: opts.step || "", channel: isVideo ? "video" : "audio" },
      });
      if (stale()) { teardownLocals(); return; }

      s.client = client; s.call = call;
      call.status$.subscribe(function (status) {
        if (stale()) return;
        if (status === "connected") {
          if (s.connected) return; // can re-emit on ICE restart
          s.connected = true;
          if (s.connectTimer) { clearTimeout(s.connectTimer); s.connectTimer = 0; }
          setStatus(s, "In call", false);
          if (s.inline) s.box.hidden = false;
          attachRemote(s, call);
          startMeters(s);
          populateDevices(s);
          if (typeof call.setInputVolume === "function") {
            Promise.resolve().then(function () { return call.setInputVolume({ volume: 125 }); })
              .catch(function () { return call.setInputVolume({ volume: 100 }); }).catch(function () {});
          }
          onState("in-call");
        } else if (status === "disconnected" || status === "disconnecting" || status === "destroyed") {
          finish(s, "ended");
        }
      });
    } catch (e) {
      teardownLocals(); // whatever this attempt created, stale or not
      if (stale()) return;
      s.client = null; s.call = null;
      if (isTransientDialError(e) && !isRetry) {
        // The timed-out client's peer connection is closed; start over with a fresh one.
        var retryGen = ++s.gen;
        setTimeout(function () {
          if (s.gen !== retryGen) return; // end() ran during the delay
          release(s); // the modal stays up: same place, still "Connecting"
          run(mode, opts, { isRetry: true, reuse: s });
        }, DIAL_RETRY_DELAY_MS);
        return;
      }
      var denied = e && (e.name === "NotAllowedError" || /permission/i.test(e.message || ""));
      finish(s, "error", denied ? "Could not start the call. Allow microphone access and try again."
        : (e && e.message) || "Could not start the call.");
    }
  }

  function end() {
    if (current) finish(current, "ended");
  }

  function setMuted(muted) {
    return current ? applyMute(current, !!muted) : false;
  }

  // No ghost calls: hang up if the tab goes away.
  global.addEventListener("pagehide", function () {
    if (current) {
      var s = current;
      s.gen++; s.done = true; clearTimers(s); release(s); current = null; closeModal(s);
      try { s.onState("ended"); } catch (_) {} // the page's button must not stay on End after bfcache
    }
    if (lingering) closeModal(lingering);
  });

  // Both modes share one slot: starting either hangs up whatever call is live.
  global.HelpCall = { start: function (o) { return run(o && o.mode === "audio" ? "audio" : "video", o); },
    end: end, setMuted: setMuted };
})(window);
