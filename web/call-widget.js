/* Raw v4-SDK click-to-call video widget for the workshop finale: replaces
   @signalwire/web-components' sw-click-to-call so we control dial params
   (autoGainControl OFF, +25% input volume for the ASR pipeline —
   voice_ai_call_test.html guidance).

   Shaped after the official <sw-call-widget>: the CTA is the trigger, and the
   call itself opens in a MODAL OVERLAY over the page (`modal` on the official
   component) with a single video pane.

   There is deliberately NO caption pane. The Live Wire feed's server-built
   `caption` field stays empty on live calls, so a caption box would promise
   a transcript it never shows. The server still builds that field
   (workshop/live_events.py, tests/test_call_captions.py): restoring a
   caption track is a client-side job, not a server one.

   The overlay deliberately mirrors this page's proven .pp-modal pattern
   (position: fixed; inset: 0) rather than inventing new fixed-position CSS:
   body[data-page="workshop"] carries `zoom: 0.8`, and .pp-modal is the layout
   already known to survive it. */
(function (global) {
  "use strict";

  // Pinned deliberately. Unpinned, this resolves to whatever is newest, so
  // prod behaviour could change with no deploy and no way to tell which build
  // a bug report came from. rc.2 is the build the remote-video and mute
  // handling was verified against on a live call; moving the pin needs fresh
  // live verification, not just a green suite.
  var SDK_URL = "https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js";
  // Subresource integrity: the browser refuses the file if its bytes change.
  var SDK_SRI = "sha384-R8RdFKLlJyUIOdefTJ/T6O7+QgBKhRkvB6bHJeYyBl64BZH4IyLkiezGj1Qf2GBz";
  var sdkPromise = null;

  // Load SignalWire's Browser SDK (v4 UMD) from their official CDN, exactly
  // once. The CDN bundle is a single UMD file that sets window.SignalWire;
  // esm.sh rebuilds break StaticCredentialProvider's internal credential
  // check, so this file must stay pinned to the CDN URL (see the orb's
  // loadSignalWireSDK in workshop.html for the same reasoning).
  function loadSDK() {
    if (global.SignalWire && global.SignalWire.SignalWire) return Promise.resolve(global.SignalWire);
    if (sdkPromise) return sdkPromise;
    sdkPromise = new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = SDK_URL;
      s.integrity = SDK_SRI;
      s.crossOrigin = "anonymous";
      s.onload = function () {
        if (global.SignalWire && global.SignalWire.SignalWire) resolve(global.SignalWire);
        else reject(new Error("SignalWire SDK loaded but SignalWire.SignalWire is missing"));
      };
      s.onerror = function () { sdkPromise = null; reject(new Error("Failed to load the SignalWire SDK")); };
      document.head.appendChild(s);
    });
    return sdkPromise;
  }

  // The v4 SDK caches the prior token-scoped session in sessionStorage and
  // silently resumes it on the next `new SignalWire()`. This page mints a
  // fresh per-dial guest token, so a resumed prior session gets rejected by
  // the space ("resource_not_allowed"). Wipe the cache before every client
  // construction to force a fresh, correctly-scoped session.
  function clearSATCache() {
    try {
      ["ci", "pt", "as-SAT"].forEach(function (k) { sessionStorage.removeItem(k); });
      for (var i = sessionStorage.length - 1; i >= 0; i--) {
        var key = sessionStorage.key(i);
        if (key && (key.indexOf("@signalwire") !== -1 || key.indexOf("signalwire") === 0)) {
          sessionStorage.removeItem(key);
        }
      }
    } catch (_) { /* sessionStorage can throw in locked-down contexts; best-effort */ }
  }

  var AUTO_HANGUP_MS = 3 * 60 * 1000; // 180s client-side safety timer, under the server's 300s max_duration.

  // Singleton: only one call-widget instance is ever live on the page.
  // mount() tears down any previous instance before creating a new one, so a
  // re-render of the mount point can never orphan a connected call.
  var activeState = null;

  // No ghost calls: hang up the live call if the tab is closed/backgrounded
  // hard enough that JS won't run again. Bound once at module level (not per
  // mount) since activeState is a singleton; each handler re-reads
  // activeState at fire time, so it is epoch-safe against remounts.
  function hangupActiveOnTeardown() {
    if (activeState && activeState.call) stop(activeState, true);
  }
  global.addEventListener("pagehide", hangupActiveOnTeardown);
  global.addEventListener("beforeunload", hangupActiveOnTeardown);

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function mount(mountEl, opts) {
    destroyActive();

    // --- Trigger: stays inline in the card, exactly where it was. ---------
    mountEl.textContent = "";
    var wrap = el("div", "scw");
    var cta = el("button", "scw-cta", opts.label || "Call");
    cta.type = "button";
    // Status lives OUTSIDE the overlay so an error raised before the overlay
    // opens (token fetch, SDK load) is still readable next to the CTA.
    var inlineStatus = el("div", "scw-status");
    inlineStatus.setAttribute("role", "status");
    wrap.appendChild(cta);
    wrap.appendChild(inlineStatus);
    mountEl.appendChild(wrap);

    // --- Overlay: one video pane, controls. -------------------------------
    // Appended to <body> (like #postprompt-modal) so no card's overflow or
    // stacking context can clip it.
    var modal = el("div", "scw-modal");
    modal.hidden = true;
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-label", "Call with Sigmond");

    var card = el("div", "scw-modal-card");

    var head = el("div", "scw-modal-head");
    head.appendChild(el("span", "scw-modal-title", "Sigmond"));
    var modalStatus = el("span", "scw-modal-status");
    modalStatus.setAttribute("role", "status");
    head.appendChild(modalStatus);

    // ONE video pane. The SDK's own media sink is hidden (see sdkSink below);
    // this is the only <video> the caller ever sees.
    var stage = el("div", "scw-stage");
    var videoWrap = el("div", "scw-video");
    var remoteVideo = document.createElement("video");
    remoteVideo.autoplay = true;
    remoteVideo.setAttribute("playsinline", "");
    remoteVideo.muted = true;   // audio rides the independent sink below
    videoWrap.appendChild(remoteVideo);

    // Self-view, picture-in-picture inside the same pane. "One video pane, not
    // two" is about the AGENT's stream: a caller who cannot see themselves
    // cannot tell whether their camera is on, framed, or covered — which
    // matters here more than on a normal call, because the agent's vision
    // reads from exactly this feed. If Sigmond says "I can't see anything",
    // this is where you find out why.
    //
    // Always muted: it is this browser's own microphone coming back, so
    // unmuting it is an instant feedback loop. Mirrored, because every video
    // app does it and an unmirrored self-view reads as broken.
    var selfVideo = document.createElement("video");
    selfVideo.className = "scw-self";
    selfVideo.autoplay = true;
    selfVideo.muted = true;
    selfVideo.setAttribute("playsinline", "");
    selfVideo.setAttribute("aria-label", "Your camera");
    selfVideo.hidden = true;    // revealed only once a local video track exists
    videoWrap.appendChild(selfVideo);
    stage.appendChild(videoWrap);

    var bar = el("div", "scw-bar");
    var meters = el("span", "scw-meters");
    meters.appendChild(el("span", "scw-meter-label", "SIGMOND"));
    var remoteMeter = document.createElement("canvas");
    remoteMeter.className = "scw-meter";
    remoteMeter.width = 60; remoteMeter.height = 14;
    remoteMeter.setAttribute("data-meter", "remote");
    meters.appendChild(remoteMeter);
    meters.appendChild(el("span", "scw-meter-label", "YOU"));
    var micMeter = document.createElement("canvas");
    micMeter.className = "scw-meter";
    micMeter.width = 60; micMeter.height = 14;
    micMeter.setAttribute("data-meter", "mic");
    meters.appendChild(micMeter);
    bar.appendChild(meters);

    var micLabel = el("label", "scw-dev");
    micLabel.hidden = true;
    micLabel.setAttribute("data-dev", "mic");
    micLabel.appendChild(el("span", null, "MIC "));
    var micSel = el("select", "scw-mic");
    micSel.setAttribute("aria-label", "Microphone");
    micLabel.appendChild(micSel);

    var spkLabel = el("label", "scw-dev");
    spkLabel.hidden = true;
    spkLabel.setAttribute("data-dev", "spk");
    spkLabel.appendChild(el("span", null, "SPEAKER "));
    var spkSel = el("select", "scw-spk");
    spkSel.setAttribute("aria-label", "Speaker");
    spkLabel.appendChild(spkSel);

    var muteBtn = el("button", "scw-mute", "Mute");
    muteBtn.type = "button";
    muteBtn.setAttribute("aria-pressed", "false");

    var endBtn = el("button", "scw-end", "End call");
    endBtn.type = "button";

    bar.appendChild(micLabel);
    bar.appendChild(spkLabel);
    bar.appendChild(muteBtn);
    bar.appendChild(endBtn);

    // The SDK's own media sink. rootElement is still handed to dial() so this
    // build renders/negotiates media exactly as it always did, but it is kept
    // hidden and the remote stream is mirrored into the single visible pane
    // above. That is what makes "one video pane, not two" true regardless of
    // whether this bundle injects its own remote + self-view elements.
    var sdkSink = el("div", "scw-sdk-sink");
    sdkSink.setAttribute("aria-hidden", "true");

    card.appendChild(head);
    card.appendChild(stage);
    card.appendChild(bar);
    card.appendChild(sdkSink);
    modal.appendChild(card);
    document.body.appendChild(modal);

    var state = {
      opts: opts,
      root: wrap,
      cta: cta,
      modal: modal,
      card: card,
      inlineStatus: inlineStatus,
      modalStatus: modalStatus,
      videoEl: videoWrap,
      remoteVideo: remoteVideo,
      selfVideo: selfVideo,
      sdkSink: sdkSink,
      micSel: micSel,
      spkSel: spkSel,
      muteBtn: muteBtn,
      muted: false,
      endBtn: endBtn,
      remoteMeter: remoteMeter,
      micMeter: micMeter,
      client: null,
      call: null,
      audioEl: null,
      audioCtx: null,
      analyser: null,
      micAnalyser: null,
      raf: 0,
      gen: 0,
      hangupTimer: 0,
      ended: false,
      connected: false,
      everConnected: false,
      lastFocus: null,
      onKeydown: null,
    };

    cta.addEventListener("click", function () { start(state); });
    endBtn.addEventListener("click", function () { stop(state); });
    muteBtn.addEventListener("click", function () { toggleMute(state); });
    // Device-select handlers are bound exactly once here (not re-bound on
    // every populateDeviceOptions() run); they read the live call/audio sink
    // off `state` at event time, so they work no matter when the options
    // were actually populated.
    micSel.addEventListener("change", function () {
      if (state.call) switchMic(state, micSel.value);
    });
    spkSel.addEventListener("change", function () {
      if (state.audioEl && typeof state.audioEl.setSinkId === "function") {
        state.audioEl.setSinkId(state.spkSel.value).catch(function () {
          setStatus(state, "Could not switch speaker.", true);
        });
      }
    });

    activeState = state;
    return { destroy: function () { destroyState(state); if (activeState === state) activeState = null; } };
  }

  function destroyActive() {
    if (activeState) { destroyState(activeState); activeState = null; }
  }

  // Forced teardown (page swapping the widget out from under a live call) —
  // no ended-dispatch/onEnded here, since this isn't a user-initiated hangup
  // and the DOM this state was bound to is about to be discarded anyway.
  function destroyState(state) {
    state.gen++;
    teardownCallResources(state);
    closeOverlay(state);
    if (state.modal && state.modal.parentNode) state.modal.parentNode.removeChild(state.modal);
  }

  // Status shows in the overlay while it is open, and next to the CTA when it
  // is not, so a pre-overlay failure is never written somewhere invisible.
  function setStatus(state, msg, isErr) {
    var target = state.modal.hidden ? state.inlineStatus : state.modalStatus;
    var other = state.modal.hidden ? state.modalStatus : state.inlineStatus;
    target.textContent = msg || "";
    target.classList.toggle("is-err", !!isErr);
    other.textContent = "";
    other.classList.remove("is-err");
  }

  // ---- Overlay open/close -------------------------------------------------

  function openOverlay(state) {
    if (!state.modal.hidden) return;
    state.lastFocus = document.activeElement;
    state.modal.hidden = false;
    document.body.classList.add("scw-modal-open");
    // Esc ends the call: the overlay must never be dismissable into a state
    // where a call is live with no visible way to hang it up.
    state.onKeydown = function (ev) {
      if (ev.key === "Escape") { ev.preventDefault(); stop(state); return; }
      if (ev.key === "Tab") trapTab(state, ev);
    };
    document.addEventListener("keydown", state.onKeydown, true);
    // End is the safe initial focus — it is enabled from the first frame.
    try { state.endBtn.focus({ preventScroll: true }); } catch (_) { state.endBtn.focus(); }
  }

  function closeOverlay(state) {
    if (state.onKeydown) {
      document.removeEventListener("keydown", state.onKeydown, true);
      state.onKeydown = null;
    }
    state.modal.hidden = true;
    document.body.classList.remove("scw-modal-open");
    if (state.lastFocus && typeof state.lastFocus.focus === "function" && state.lastFocus.isConnected) {
      try { state.lastFocus.focus({ preventScroll: true }); } catch (_) { /* best-effort */ }
    }
    state.lastFocus = null;
  }

  function trapTab(state, ev) {
    var focusables = state.card.querySelectorAll(
      'button:not([disabled]), select:not([disabled]), [href], [tabindex]:not([tabindex="-1"])');
    var visible = [];
    for (var i = 0; i < focusables.length; i++) {
      var n = focusables[i];
      if (n.offsetParent !== null || n === document.activeElement) visible.push(n);
    }
    if (!visible.length) return;
    var first = visible[0], last = visible[visible.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
  }

  // ---- Call lifecycle -----------------------------------------------------

  var DIAL_RETRY_DELAY_MS = 1500;

  // Is this dial failure worth one more attempt?
  //
  // The failure this exists for carried no useful name and no message: it
  // stringified as "[object TimeoutErrorImpl]", so String(e) is checked too.
  // Everything else -- a denied microphone above all -- must fail fast, since
  // retrying a permission denial just shows the same dialog again.
  function isTransientDialError(e) {
    if (!e) return false;
    var probe = (e.name || "") + " " + (e.message || "") + " " + String(e);
    return /timeout/i.test(probe);
  }

  async function start(state) {
    var myGen = ++state.gen;
    var stale = function () { return myGen !== state.gen; };

    state.ended = false;
    state.connected = false;
    state.everConnected = false;
    state.cta.classList.add("is-busy");
    state.cta.disabled = true;
    // End must be clickable the instant connecting starts (safety rule).
    state.endBtn.disabled = false;
    openOverlay(state);
    setStatus(state, "Connecting…", false);

    // Held in LOCALS, not `state`, until this attempt has passed every
    // staleness check below. Two (or more) starts can overlap while each
    // awaits — e.g. a click during connect immediately followed by End then
    // CTA again — and an older attempt resolving late must never publish
    // its client/call over a newer generation's, nor tear down that newer
    // generation's live objects out from under it.
    var client = null, call = null;
    var teardownLocals = function () {
      try { call && call.hangup(); } catch (_) {}
      try { client && client.disconnect(); } catch (_) {}
    };

    try {
      var cfg = await state.opts.getConfig();
      if (!cfg || !cfg.token) throw new Error((cfg && cfg.error) || "Could not get a call token.");
      if (stale()) return;

      var SW = await loadSDK();
      if (stale()) return;
      clearSATCache();

      var cp = new SW.StaticCredentialProvider({ token: cfg.token });
      client = new SW.SignalWire(cp, { logLevel: "warn" });
      if (stale()) { teardownLocals(); return; }

      call = await client.dial(cfg.destination, {
        rootElement: state.sdkSink,
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: false },
        video: true,
        // `video: true` only offers to SEND the camera. receiveVideo is what
        // asks to RECEIVE, and rc.2 defaults it to FALSE (receiveAudio defaults
        // true, which is why audio always worked and video never did). Without
        // it the SDK computes videoDirection = getDirection(send=true,
        // recv=false) = "sendonly" and calls createOffer with
        // offerToReceiveVideo:false, so the agent has no direction to send the
        // avatar on: the SDP shows `m=video sendonly` / answer `recvonly`,
        // with the remote video track muted:true and videoWidth 0 all call.
        receiveVideo: true,
        // Inert on @signalwire/js (0 occurrences in the rc.2 and rc.5
        // bundles) -- it was an option of the retired @signalwire/client
        // build. Harmless, and pinned by tests; receiveVideo above is what
        // does the work. Do not drop receiveVideo for it.
        negotiateVideo: true,
        userVariables: { showcase_session_id: state.opts.sessionId, channel: "video" },
      });
      if (stale()) { teardownLocals(); return; }

      // Only now — having survived every await above without a newer
      // generation superseding us — publish this attempt as the widget's
      // live call.
      state.client = client;
      state.call = call;

      call.status$.subscribe(function (status) {
        if (stale()) return;
        if (status === "connected") {
          // Once-guard: status$ can re-emit "connected" (e.g. ICE restarts);
          // only run the connect side-effects on the first emission for
          // this call, so sw-dial/setInputVolume/populateDeviceOptions
          // never double-fire.
          if (state.everConnected) return;
          state.everConnected = true;
          state.connected = true;
          setStatus(state, "Connected", false);
          state.cta.classList.remove("is-busy");
          document.dispatchEvent(new CustomEvent("sw-dial"));
          onConnected(state, call);
        } else if (status === "disconnected" || status === "disconnecting" || status === "destroyed") {
          stop(state);
        }
      });

      // Safety: 3-minute client-side auto-hangup, independent of any
      // server-side max_duration.
      state.hangupTimer = setTimeout(function () {
        if (!stale()) stop(state);
      }, AUTO_HANGUP_MS);
    } catch (e) {
      // Tear down whatever THIS attempt created, regardless of staleness —
      // repeated/overlapping failed dials must not stack live WebSocket
      // sessions. Only touch shared `state`/the UI when this attempt is
      // still the current generation (a stale attempt's client/call was
      // never published to `state`, so there is nothing there to clear).
      teardownLocals();
      if (stale()) return;
      state.client = null; state.call = null;

      // A session's very first dial races the platform publishing the address
      // that was provisioned moments earlier at token time, and loses: it
      // times out while the second attempt connects. Left alone, that is a
      // dead end for every first-time visitor.
      //
      // Re-enter start() for a fresh client rather than re-dialing this one:
      // the timed-out client's peer connection is already closed, which is why
      // it also logs "addTransceiver ... signalingState is 'closed'". Once
      // only, so a real outage does not turn into a retry loop.
      if (isTransientDialError(e) && !state.dialRetried) {
        state.dialRetried = true;
        setStatus(state, "Connecting…", false);
        setTimeout(function () {
          if (stale()) return;          // superseded by a newer attempt
          start(state);
        }, DIAL_RETRY_DELAY_MS);
        return;
      }

      var denied = e && (e.name === "NotAllowedError" || /permission/i.test(e.message || ""));
      // Close first, so setStatus writes to the inline line the user can
      // still see once the overlay is gone.
      resetToIdle(state);
      setStatus(state, denied ? "Could not start the call — mic permission?" : (e && e.message) || "Could not start the call.", true);
    }
  }

  // The remote stream the SDK hands back is not the whole story. Measured on a
  // live call with @signalwire/js 4.0.0-rc.2: the peer connection's receivers
  // carried {audio, video} while call.remoteStream carried audio ONLY, so the
  // <video> got a stream with no video track and the pane stayed black for the
  // entire call. The video track can also arrive after connect (it reports
  // muted:true until frames start), so a one-shot read is never enough.
  //
  // Take video straight from the receivers, which is the one source present on
  // every build, and keep listening so a late track still lands.
  function ensureRemoteVideo(state) {
    var call = state.call;
    var pc = call && call.peer && call.peer.instance;
    if (!pc || typeof pc.getReceivers !== "function") return;

    var attach = function () {
      var v = state.remoteVideo;
      if (!v) return;
      var incoming = pc.getReceivers()
        .map(function (r) { return r.track; })
        .filter(function (t) { return t && t.kind === "video"; });
      if (!incoming.length) return;
      var cur = v.srcObject;
      if (cur && typeof cur.getVideoTracks === "function" && cur.getVideoTracks().length) {
        return;                     // already showing video, leave it alone
      }
      // Video-only: audio is carried exclusively by the independent always-
      // unmuted <audio> sink, so unmuting here would play the agent twice.
      v.srcObject = new MediaStream(incoming);
      v.muted = true;
      v.play().catch(function () {});
    };

    attach();
    if (!state.remoteTrackListener) {
      state.remoteTrackListener = function () { attach(); };
      pc.addEventListener("track", state.remoteTrackListener);
    }
  }

  async function onConnected(state, call) {
    var remote = call.remoteStream || (call.peer && call.peer.remoteStream) || null;
    var local = call.localStream || (call.peer && call.peer.localStream) || null;
    var reduced = global.matchMedia && global.matchMedia("(prefers-reduced-motion: reduce)").matches;

    if (remote) {
      attachRemoteStream(state, remote, reduced);
      // remote may be audio-only (rc.2 always is); pull video from the receivers.
      ensureRemoteVideo(state);
    } else if (call.remoteStream$ && typeof call.remoteStream$.subscribe === "function") {
      // Some builds deliver the remote stream late via an observable. Absent
      // from rc.2 entirely, so this branch is only for older builds.
      var gen = state.gen;
      call.remoteStream$.subscribe(function (s) {
        if (s && gen === state.gen && !state.audioEl) attachRemoteStream(state, s, reduced);
      });
      ensureRemoteVideo(state);
    } else {
      // No MediaStream from the SDK at all: build one from the receivers first,
      // which is the one source every build has, and only fall back to moving
      // the SDK's own element if that finds no video either.
      ensureRemoteVideo(state);
      // Last resort: this SDK build exposes none of remoteStream,
      // peer.remoteStream, or remoteStream$, so there is no MediaStream to
      // mirror. Promote whatever the SDK rendered into its hidden sink up
      // into the visible pane instead of leaving a black rectangle — still
      // exactly one visible <video>.
      promoteSdkVideo(state);
    }

    if (local) attachSelfView(state, local);

    if (!reduced && local && !state.micAnalyser) {
      if (!state.audioCtx) state.audioCtx = new (global.AudioContext || global.webkitAudioContext)();
      var a2 = state.audioCtx.createAnalyser(); a2.fftSize = 256;
      state.audioCtx.createMediaStreamSource(local).connect(a2);
      state.micAnalyser = a2;
    }
    if (!reduced && !state.raf && (state.analyser || state.micAnalyser)) drawMeters(state);

    // Input volume boost, per the ASR pipeline guidance: try +25%, fall back
    // to unity gain if the SDK build rejects the higher value.
    if (typeof call.setInputVolume === "function") {
      try { await call.setInputVolume({ volume: 125 }); }
      catch (_) { try { await call.setInputVolume({ volume: 100 }); } catch (_) {} }
    }

    populateDeviceOptions(state);
  }

  // Fallback path only: move the SDK's own remote <video> out of the hidden
  // sink and into the visible pane. Any further elements the SDK rendered
  // (e.g. a local self-view) stay hidden in the sink, so the caller still
  // sees a single pane.
  function promoteSdkVideo(state) {
    var v = state.sdkSink.querySelector("video");
    if (!v) return;
    state.remoteVideo.hidden = true;
    v.muted = false;
    v.volume = 1;
    v.setAttribute("playsinline", "");
    state.videoEl.appendChild(v);
    v.play().catch(function () {});
  }

  // Show the caller their own camera. Stays hidden when the local stream
  // carries no video track at all (mic-only permission, no camera on the
  // machine), because an empty black rectangle in the corner reads as a bug
  // rather than as "you have no camera".
  function attachSelfView(state, local) {
    var v = state.selfVideo;
    if (!v) return;
    var hasVideo = typeof local.getVideoTracks === "function" &&
                   local.getVideoTracks().length > 0;
    if (!hasVideo) { v.hidden = true; v.srcObject = null; return; }
    v.srcObject = local;
    v.muted = true;             // our own mic returning: never unmute
    v.hidden = false;
    v.play().catch(function () {});
  }

  function attachRemoteStream(state, remote, reduced) {
    // VIDEO — the one pane we own. Kept muted: audio is carried exclusively
    // by the independent sink below so we never double-play the same stream.
    state.remoteVideo.srcObject = remote;
    state.remoteVideo.muted = true;
    state.remoteVideo.play().catch(function () {});

    // CRITICAL: independent, always-unmuted audio sink from the raw remote
    // stream, regardless of what the SDK's own element does with audio. This
    // guards against SDK builds that render the remote stream in a
    // <video muted>, making the agent inaudible, so audio here never depends
    // on the SDK's internal muting behavior.
    if (!state.audioEl) {
      var a = document.createElement("audio");
      a.autoplay = true;
      a.setAttribute("playsinline", "");
      a.style.display = "none";
      a.muted = false;
      a.volume = 1;
      a.srcObject = remote;
      document.body.appendChild(a);
      a.play().catch(function () {});
      state.audioEl = a;
    }

    if (!reduced && !state.analyser) {
      if (!state.audioCtx) state.audioCtx = new (global.AudioContext || global.webkitAudioContext)();
      var a1 = state.audioCtx.createAnalyser(); a1.fftSize = 256;
      state.audioCtx.createMediaStreamSource(remote).connect(a1);
      state.analyser = a1;
      if (!state.raf) drawMeters(state);
    }

    // The speaker select can only target a real sink once the independent
    // audio element above exists, so re-run device population now.
    populateDeviceOptions(state);
  }

  function drawMeter(canvas, analyser, color) {
    var g = canvas.getContext("2d");
    var W = canvas.width, H = canvas.height;
    g.clearRect(0, 0, W, H);
    var level = 0;
    if (analyser) {
      var data = new Uint8Array(analyser.frequencyBinCount);
      analyser.getByteFrequencyData(data);
      var sum = 0;
      for (var i = 1; i < 17 && i < data.length; i++) sum += data[i];
      level = Math.min(1, (sum / 16) / 160);
    }
    var w = Math.max(2, level * W);
    g.fillStyle = color;
    g.globalAlpha = 0.4 + level * 0.6;
    g.fillRect(0, 0, w, H);
    g.globalAlpha = 1;
  }

  function drawMeters(state) {
    if (state.ended || !state.root.isConnected) { state.raf = 0; return; }
    drawMeter(state.remoteMeter, state.analyser, "#6ea0ff");
    drawMeter(state.micMeter, state.micAnalyser, "#F72A72");
    state.raf = requestAnimationFrame(function () { drawMeters(state); });
  }

  // Fills the mic/speaker <select>s and reveals their labels once options
  // exist (orb pattern); does NOT bind change listeners — those are bound
  // once in mount() and read `state` at event time.
  async function populateDeviceOptions(state) {
    var devices = [];
    try { devices = await navigator.mediaDevices.enumerateDevices(); } catch (_) { return; }

    var fill = function (sel, list, fallback) {
      sel.textContent = "";
      list.forEach(function (d, i) {
        var o = document.createElement("option");
        o.value = d.deviceId;
        o.textContent = d.label || (fallback + " " + (i + 1));
        sel.appendChild(o);
      });
      sel.closest(".scw-dev").hidden = false;
    };

    var mics = devices.filter(function (d) { return d.kind === "audioinput" && d.deviceId; });
    if (mics.length) fill(state.micSel, mics, "Microphone");

    var speakers = devices.filter(function (d) { return d.kind === "audiooutput" && d.deviceId; });
    if (speakers.length && state.audioEl && typeof state.audioEl.setSinkId === "function") {
      fill(state.spkSel, speakers, "Speaker");
    }
  }

  // ---- Mute --------------------------------------------------------------

  // Three sources, in order. `peer.localStream` is the path the reference
  // demos single out as the one that works (web/apps/santa/app.js:348); the
  // peer connection's senders are the last resort.
  function localAudioTracks(state) {
    var call = state.call;
    if (!call) return [];
    if (call.localStream) {
      var a = call.localStream.getAudioTracks();
      if (a.length) return a;
    }
    if (call.peer && call.peer.localStream) {
      var b = call.peer.localStream.getAudioTracks();
      if (b.length) return b;
    }
    var pc = call.peer && call.peer.instance;
    if (pc && typeof pc.getSenders === "function") {
      return pc.getSenders()
        .filter(function (s) { return s.track && s.track.kind === "audio"; })
        .map(function (s) { return s.track; });
    }
    return [];
  }

  // Returns whether a track was actually reached, so the button never reports
  // a mute that did not happen.
  function applyMute(state, muted) {
    var tracks = localAudioTracks(state);
    if (!tracks.length) return false;
    tracks.forEach(function (t) { t.enabled = !muted; });
    return true;
  }

  function renderMuteBtn(state) {
    state.muteBtn.textContent = state.muted ? "Unmute" : "Mute";
    state.muteBtn.setAttribute("aria-pressed", String(state.muted));
    state.muteBtn.classList.toggle("is-muted", state.muted);
  }

  function toggleMute(state) {
    var next = !state.muted;
    if (!applyMute(state, next)) {
      setStatus(state, "Could not mute the microphone.", true);
      return;
    }
    state.muted = next;
    renderMuteBtn(state);
    setStatus(state, state.muted ? "Microphone muted" : "Connected", false);
  }

  // A device switch hands back an enabled track by default, so a muted user
  // would silently go live again after changing microphones.
  function reapplyMute(state) {
    if (state.muted) applyMute(state, true);
  }

  async function switchMic(state, deviceId) {
    var call = state.call;
    var gen = state.gen;
    try {
      // rc line: the self participant re-applies audio constraints, and the
      // SDK swaps the sender's track itself if applyConstraints refuses.
      if (call.self && typeof call.self.setAudioInputDeviceConstraints === "function") {
        var applied = await call.self.setAudioInputDeviceConstraints({ deviceId: { exact: deviceId } });
        if (applied === false) throw new Error("audio constraints did not reach the call");
        reapplyMute(state);
        return;
      }
      if (typeof call.updateMicrophone === "function") {
        await call.updateMicrophone({ deviceId: { exact: deviceId } });
        reapplyMute(state);
        return;
      }
      var pc = call.peer && call.peer.instance;
      if (!(pc && typeof pc.getSenders === "function")) throw new Error("no peer connection");
      var media = await navigator.mediaDevices.getUserMedia({ audio: { deviceId: { exact: deviceId } } });
      if (gen !== state.gen) { media.getTracks().forEach(function (t) { t.stop(); }); return; }
      var track = media.getAudioTracks()[0];
      var sender = pc.getSenders().find(function (s) { return s.track && s.track.kind === "audio"; });
      if (!sender) throw new Error("no audio sender");
      var old = sender.track;
      await sender.replaceTrack(track);
      if (old) { try { old.stop(); } catch (_) {} }
      if (state.audioCtx && state.micAnalyser) {
        var analyser = state.audioCtx.createAnalyser(); analyser.fftSize = 256;
        state.audioCtx.createMediaStreamSource(media).connect(analyser);
        state.micAnalyser = analyser;
      }
      reapplyMute(state);
    } catch (_) {
      setStatus(state, "Could not switch microphone.", true);
    }
  }

  function resetToIdle(state) {
    state.cta.classList.remove("is-busy");
    state.cta.disabled = false;
    closeOverlay(state);
    try { state.remoteVideo.pause(); state.remoteVideo.srcObject = null; } catch (_) {}
    state.remoteVideo.hidden = false;
    // Release the camera preview and re-hide it, so the next dial starts from
    // "no self-view" rather than a frozen last frame of the previous call.
    try { state.selfVideo.pause(); state.selfVideo.srcObject = null; } catch (_) {}
    state.selfVideo.hidden = true;
    // Drop any element the SDK rendered (including one promoted into the
    // visible pane by the fallback path) so the next dial starts clean. The
    // self-view is ours, not the SDK's, so it must survive this sweep.
    var extras = state.videoEl.querySelectorAll("video");
    for (var i = 0; i < extras.length; i++) {
      if (extras[i] !== state.remoteVideo && extras[i] !== state.selfVideo) {
        extras[i].remove();
      }
    }
    state.sdkSink.textContent = "";
    state.micSel.textContent = "";
    state.spkSel.textContent = "";
    state.micSel.closest(".scw-dev").hidden = true;
    state.spkSel.closest(".scw-dev").hidden = true;
    // A muted call must never leave the NEXT dial silently muted.
    state.muted = false;
    renderMuteBtn(state);
  }

  // Releases every live resource a dial may have created: hung-up call,
  // disconnected client, closed AudioContext, removed audio sink, cleared
  // timers/RAF loop. Shared by stop() (user hangup), the start() error path
  // (item: repeated failed dials must not stack live sessions), and
  // destroyState() (forced teardown on re-mount).
  function teardownCallResources(state) {
    if (state.hangupTimer) { clearTimeout(state.hangupTimer); state.hangupTimer = 0; }
    cancelAnimationFrame(state.raf); state.raf = 0;
    try { state.call && state.call.hangup(); } catch (_) {}
    try { state.client && state.client.disconnect(); } catch (_) {}
    try { state.audioCtx && state.audioCtx.close(); } catch (_) {}
    if (state.audioEl) {
      try { state.audioEl.pause(); state.audioEl.srcObject = null; state.audioEl.remove(); } catch (_) {}
    }
    state.client = null; state.call = null;
    state.audioCtx = null; state.analyser = null; state.micAnalyser = null;
    state.audioEl = null;
    // The closed peer connection takes the listener with it; clearing the flag
    // is what lets the NEXT call register its own.
    state.remoteTrackListener = null;
  }

  function stop(state, silent) {
    state.gen++; // invalidate any in-flight start()
    // A call that never reached "connected" (e.g. End clicked mid-dial, or
    // the dial simply failed) must not fire sw-call-ended/onEnded — the
    // finale would otherwise poll for a post-prompt summary that was never
    // generated. `silent` (pagehide/beforeunload teardown) suppresses it too:
    // the page is being torn down or bfcache-snapshotted, not user-ended, so
    // a finale modal must not appear on restore.
    var shouldNotify = state.connected && !state.ended && !silent;
    teardownCallResources(state);
    resetToIdle(state);
    setStatus(state, "", false);
    // Fresh retry budget per call. Without this only the first dial of a page
    // load could ever retry, and a later one would dead-end the same way.
    state.dialRetried = false;
    state.connected = false;
    state.everConnected = false;
    if (shouldNotify) {
      state.ended = true;
      document.dispatchEvent(new CustomEvent("sw-call-ended"));
      if (typeof state.opts.onEnded === "function") state.opts.onEnded();
    }
  }

  global.ShowcaseCallWidget = { mount: mount, destroy: destroyActive };
})(window);
