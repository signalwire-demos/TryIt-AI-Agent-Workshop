// Shared WebRTC call lifecycle for all showcase experiences.
// Hygiene rules baked in here apply to every experience automatically:
// dial-abort guard, 180s client auto-hangup with countdown, hang up
// enabled the moment a call attempt begins, and teardown on tab close.
class ShowcaseCall {
  constructor(opts) {
    this.experience = opts.experience;
    // Additive: extra userVariables a page wants dialed with every call
    // (e.g. order_desk's handoff_root). Merged first so the two standard
    // keys below always win -- a page cannot spoof the session id.
    this.userVariables = Object.assign({}, opts.userVariables || {});
    this.videoContainer = opts.videoContainer;
    this.connectBtn = opts.connectBtn;
    this.disconnectBtn = opts.disconnectBtn;
    this.statusEl = opts.statusEl;
    this.video = !!opts.video;
    this.placeholderHtml = opts.placeholderHtml;
    this.connectedText = opts.connectedText;
    this.maxSeconds = opts.maxSeconds || 180;
    this.onEvent = opts.onEvent || (() => {});
    this.onDisconnect = opts.onDisconnect || (() => {});
    // Additive hook: fires 'connecting' | 'live' | 'idle' as the call moves
    // through its lifecycle. Default no-op so existing demos are unaffected;
    // the voice-orb demos (ginos, utility) use it to drive CallOrb.setState().
    this.onStateChange = opts.onStateChange || (() => {});

    this.client = null;
    this.roomSession = null;
    this.isConnected = false;
    this.inFlight = false;
    this.autoHangupTimer = null;
    this.countdownTimer = null;

    // Device-controls state (mic/speaker selects + mute), built into
    // .call-controls once a call is live and torn down on disconnect.
    this._deviceRow = null;
    this._micSelect = null;
    this._spkSelect = null;
    this._muteBtn = null;
    this._muted = false;
    this._mediaEl = null;
    this._mediaObserver = null;
    // Handles for the two epoch-guarded rechecks below, so a stale one can be
    // cancelled instead of just left to no-op against a bumped epoch.
    this._watchdogRecheckTimer = null;
    this._peerRecheckTimer = null;
    // Idempotency guard: every remote-initiated termination path (room.left,
    // destroy, a media watchdog, the local disconnect() button, the
    // auto-hangup timer) funnels into handleDisconnect(). Several of them can
    // fire for the same drop (e.g. destroy + track 'ended'), so the first one
    // through wins and the rest are no-ops. Reset at the top of connect().
    this._downAlready = false;
    // Epoch counter: every listener bound inside connect() (session.on
    // handlers, the media watchdog, the peer-connection state watcher)
    // captures the epoch at bind time and checks it before acting. Without
    // this, a stale listener from a previous call (e.g. its room.left
    // arriving late, or its MutationObserver picking up call #2's freshly
    // inserted <video>) can tear down or misattribute state for a call that
    // has already moved on.
    this._epoch = 0;
    this._devicechangeHandler = null;
    // Discriminates a locally-initiated hangup (disconnect()/destroy()) from
    // a remote drop (room.left, destroy, watchdogs) so onDisconnect callers
    // can tell the two apart instead of treating every teardown as a failure.
    this._localHangup = false;
    // Additive, optional hook to the CallOrb driving this call's UI (if any).
    // Lets switchMic() refresh the orb's local-stream analyser after a
    // device change; a no-op when no orb is bound.
    this._orb = null;

    this.connect = this.connect.bind(this);
    this.disconnect = this.disconnect.bind(this);
    this._handleRoomEvent = (params) => this.handleUserEvent(params);

    this.connectBtn.addEventListener('click', this.connect);
    this.disconnectBtn.addEventListener('click', this.disconnect);

    this._onPageTeardown = () => {
      try { if (this.roomSession) this.roomSession.hangup(); } catch (e) { /* closing */ }
    };
    // Best-effort teardown if the tab closes mid-call.
    window.addEventListener('beforeunload', this._onPageTeardown);
    window.addEventListener('pagehide', this._onPageTeardown);

    this.logEvent('demo_opened');
  }

  // Additive: bind the CallOrb instance driving this call's UI, if any, so
  // switchMic() can refresh its local-stream analyser after a device change.
  bindOrb(orb) {
    this._orb = orb || null;
  }

  logEvent(event_type) {
    fetch('/api/events', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ event_type, experience: this.experience })
    }).catch(err => console.error(err));
  }

  async connect(extraVars) {
    // connect is bound directly as the Connect button's own click listener
    // (see this.connectBtn.addEventListener('click', this.connect) below),
    // so a plain click invokes connect(mouseEvent). A MouseEvent is not a
    // plain userVariables bag; Object.assign-ing it would copy its own
    // enumerable properties (isTrusted, etc.) into userVariables for every
    // demo. Only a real extra-vars object is merged.
    if (extraVars && !(extraVars instanceof Event)) Object.assign(this.userVariables, extraVars);
    if (this.isConnected || this.inFlight) return;
    this.inFlight = true;
    this._downAlready = false;
    this._localHangup = false;
    this._epoch += 1;
    const epoch = this._epoch;
    this._clearWatchdogTimers();
    this.updateButtons();
    this.updateStatus('connecting', 'Getting token...');
    this.onStateChange('connecting');
    try {
      const resp = await window.provisionFetch(`/api/token/${this.experience}`);
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}));
        const err = new Error(body.detail || 'Token failed');
        err.status = resp.status;
        throw err;
      }
      const { token, address } = await resp.json();
      if (!this.inFlight) return; // user pressed Hang up while we fetched

      // The SDK resumes a prior session from sessionStorage (ci/pt/as-SAT),
      // which stays scoped to the PREVIOUS page's guest token. Each experience
      // mints its own token, so a resumed session gets resource_not_allowed
      // on the new address. Clear the cache so every connect authenticates
      // with the token minted for THIS experience.
      ['ci-SAT', 'pt-SAT', 'as-SAT'].forEach((k) => {
        try { sessionStorage.removeItem(k); } catch (e) { /* storage disabled */ }
      });

      this.client = await window.SignalWire.SignalWire({ token, logLevel: 'warn' });
      this.client.on('user_event', this._handleRoomEvent);
      this.client.on('calling.user_event', this._handleRoomEvent);
      this.client.on('signalwire.event', (p) => {
        if (p.event_type === 'user_event') this._handleRoomEvent(p.params || p);
      });

      this.updateStatus('connecting', 'Dialing Sigmond...');
      const session = await this.client.dial({
        to: address,
        rootElement: this.videoContainer,
        // AGC OFF, matching call-widget.js and every hosted app: automatic
        // gain rides the level up and down mid-sentence and the ASR pipeline
        // reads that variation as word boundaries. The paired +25% input
        // volume is applied after connect (setInputVolume below) because the
        // SDK exposes `inputVolume` read-only and only takes a value through
        // the setter.
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: false },
        video: this.video,
        negotiateVideo: this.video,
        userVariables: Object.assign({}, this.userVariables, {
          showcase_session_id: String(window.SHOWCASE_SESSION_ID),
          experience: this.experience
        })
      });
      this.roomSession = session;
      if (!this.inFlight) { // user cancelled mid-dial: tear down immediately, no ghost call
        try { await session.hangup(); } catch (e) { console.error(e); }
        this.handleDisconnect();
        return;
      }

      session.on('user_event', this._handleRoomEvent);
      session.on('room.joined', () => {
        // Stale listener from a call this instance has since moved on from
        // (e.g. a very late room.joined after the user hung up and redialed).
        if (epoch !== this._epoch) return;
        // User pressed Hang up while `start()` was still resolving: disconnect()
        // already nulled this.roomSession, so bail via the captured closure
        // reference instead of leaving the call live until the server's cap.
        if (!this.inFlight) {
          try { session.hangup(); } catch (e) { console.error(e); }
          return;
        }
        this.logEvent('call_started');
        this.isConnected = true;
        this.startAutoHangupCountdown();
        this.updateButtons();
        const ph = this.videoContainer.querySelector('.placeholder');
        if (ph) ph.style.display = 'none';
        this._attachMediaElement(epoch);
        this._attachPeerWatchdog(session, epoch);
        this.buildDeviceRow();
        this._boostInputVolume(session);
        this.onStateChange('live');
      });
      session.on('room.left', () => { if (epoch === this._epoch) this.handleDisconnect(); });
      session.on('destroy', () => { if (epoch === this._epoch) this.handleDisconnect(); });

      await session.start();
    } catch (err) {
      console.error(err);
      const micBlocked = err && (err.name === 'NotAllowedError'
        || err.name === 'NotFoundError'
        || /permission denied|not allowed|requested device not found/i.test(err.message || ''));
      this.updateStatus('error',
        err.status === 429 ? err.message
        : micBlocked ? 'Microphone blocked. Allow mic access for this site, then try again.'
        : 'Connection failed');
      this.handleDisconnect();
    }
  }

  async disconnect() {
    this._localHangup = true;
    this.inFlight = false; // cancels a dial that is still in flight
    try { if (this.roomSession) await this.roomSession.hangup(); }
    catch (e) { console.error(e); }
    this.handleDisconnect();
  }

  // Full teardown for demo switches: hang up, then release every handle the
  // constructor grabbed so the instance can be garbage collected. Without
  // this, each mount leaked an instance via the window listeners.
  destroy() {
    this._localHangup = true;
    this.disconnect();
    window.removeEventListener('beforeunload', this._onPageTeardown);
    window.removeEventListener('pagehide', this._onPageTeardown);
    this.connectBtn.removeEventListener('click', this.connect);
    this.disconnectBtn.removeEventListener('click', this.disconnect);
  }

  startAutoHangupCountdown() {
    this.clearTimers();
    let remaining = this.maxSeconds;
    const render = () => {
      const m = Math.floor(remaining / 60);
      const s = String(remaining % 60).padStart(2, '0');
      this.updateStatus('connected', `${this.connectedText} Auto-ends in ${m}:${s}`);
    };
    render();
    this.countdownTimer = setInterval(() => {
      remaining -= 1;
      if (remaining > 0) render();
    }, 1000);
    this.autoHangupTimer = setTimeout(() => {
      this.updateStatus('disconnected', 'Call ended automatically');
      this.disconnect();
    }, this.maxSeconds * 1000);
  }

  clearTimers() {
    if (this.autoHangupTimer) { clearTimeout(this.autoHangupTimer); this.autoHangupTimer = null; }
    if (this.countdownTimer) { clearInterval(this.countdownTimer); this.countdownTimer = null; }
  }

  // Cancel the media watchdog's 2s recheck and the peer watchdog's 8s
  // 'disconnected' recheck. Called on every new connect() (a previous call's
  // pending recheck is irrelevant to a fresh call) and from handleDisconnect
  // (the call is already down, no recheck needed).
  _clearWatchdogTimers() {
    if (this._watchdogRecheckTimer) { clearTimeout(this._watchdogRecheckTimer); this._watchdogRecheckTimer = null; }
    if (this._peerRecheckTimer) { clearTimeout(this._peerRecheckTimer); this._peerRecheckTimer = null; }
  }

  handleDisconnect() {
    // Several termination paths (room.left, destroy, the media watchdog, the
    // local disconnect() button, the auto-hangup timer) can all fire for the
    // same drop; only the first should tear the UI down.
    if (this._downAlready) return;
    this._downAlready = true;
    this._clearWatchdogTimers();
    const wasConnected = this.isConnected;
    this.isConnected = false; this.inFlight = false; this.roomSession = null;
    // Release the client's websocket session so nothing token-scoped
    // lingers for the next experience page.
    if (this.client) {
      try { this.client.disconnect(); } catch (e) { /* already gone */ }
      this.client = null;
    }
    this.clearTimers();
    this.teardownDeviceRow();
    this.videoContainer.innerHTML = this.placeholderHtml;
    if (!this.statusEl.textContent.includes('automatically')
        && !this.statusEl.className.includes('error')) {
      this.updateStatus('disconnected', 'Call ended');
    }
    this.updateButtons();
    if (wasConnected) {
      this.logEvent('call_ended');
    }
    this.onStateChange('idle');
    this.onDisconnect(wasConnected, this._localHangup);
  }

  // The other half of the Voice-AI audio default (autoGainControl: false is
  // in the dial options above). A flat +25% so a quiet laptop mic still lands
  // in the ASR pipeline's range. The SDK documents 0-100, so a build that
  // rejects 125 falls back to unity gain -- and neither attempt is allowed to
  // reject, because a call running at the mic's own level is fine and a call
  // that dies on a volume tweak is not. Fire-and-forget: nothing downstream
  // waits on it. The hosted apps get the same treatment from _bridge.js.
  async _boostInputVolume(session) {
    if (!session || typeof session.setInputVolume !== 'function') return;
    try { await session.setInputVolume({ volume: 125 }); }
    catch (e) {
      try { await session.setInputVolume({ volume: 100 }); } catch (e2) {}
    }
  }

  // ---- Device controls (mic/speaker/mute) --------------------------------
  // Additive to every demo: built into .call-controls once a call goes live,
  // removed on every disconnect so it never survives into the next call or
  // the next demo's mount (see teardownDeviceRow()).

  _attachMediaElement(epoch) {
    // The SDK attaches the remote stream to a <video> or <audio> element it
    // inserts into rootElement (this.videoContainer); timing is async, so
    // grab it now and fall back to a MutationObserver if it isn't there yet.
    const existing = this.videoContainer.querySelector('video, audio');
    if (existing) {
      this._mediaEl = existing;
      this._attachWatchdog(existing, epoch);
      return;
    }
    this._mediaObserver = new MutationObserver(() => {
      // A previous call's observer that never found its element before the
      // user redialed: the container now belongs to call #2, so stop
      // watching instead of misattributing its <video> to this epoch.
      if (epoch !== this._epoch) {
        this._mediaObserver.disconnect();
        this._mediaObserver = null;
        return;
      }
      const el = this.videoContainer.querySelector('video, audio');
      if (el) {
        this._mediaEl = el;
        this._attachWatchdog(el, epoch);
        this._mediaObserver.disconnect();
        this._mediaObserver = null;
      }
    });
    this._mediaObserver.observe(this.videoContainer, { childList: true, subtree: true });
  }

  // Shared "is the call actually dead" predicate for both the media watchdog
  // recheck and the peer watchdog's 'disconnected' recheck. A missing peer
  // connection is NOT evidence of death -- mid-renegotiation (exactly the
  // swml_transfer case) the SDK can momentarily have no `peer.instance`
  // while it builds the replacement, so treat that as "not proven dead" and
  // let room.left/destroy handle real termination instead.
  _isPeerDead(pc) {
    if (!pc) return false;
    const cs = pc.connectionState;
    const ics = pc.iceConnectionState;
    const dead = new Set(['failed', 'closed', 'disconnected']);
    return dead.has(cs) || dead.has(ics);
  }

  // Media watchdog: an audio track ending is a *signal* something happened,
  // not proof the call is dead — swml_transfer can legitimately renegotiate
  // (e.g. a video call's local video track has nothing to do with an
  // audio-only transfer target and video-only tracks end mid-transfer while
  // audio keeps flowing on a healthy call). Only audio tracks are watched,
  // and even then a short recheck delay lets renegotiation settle before the
  // peer connection state is trusted as the actual verdict. Note this does
  // not survive the SDK swapping `srcObject` for a new MediaStream after
  // renegotiation -- it is a best-effort backstop, not a guarantee.
  _attachWatchdog(media, epoch) {
    if (!media) return;
    const onEnded = () => {
      if (epoch !== this._epoch) return;
      if (this._watchdogRecheckTimer) clearTimeout(this._watchdogRecheckTimer);
      this._watchdogRecheckTimer = setTimeout(() => {
        this._watchdogRecheckTimer = null;
        if (epoch !== this._epoch) return;
        const pc = this.roomSession && this.roomSession.peer && this.roomSession.peer.instance;
        // A momentarily-missing pc mid-renegotiation is not death (see
        // _isPeerDead); it returns false and this recheck is a no-op, which
        // is correct -- a truly dead call still gets room.left/destroy.
        if (this._isPeerDead(pc)) this.handleDisconnect();
      }, 2000);
    };
    const bind = () => {
      if (epoch !== this._epoch) return; // stale call, container has moved on
      if (!media.srcObject) return;
      media.srcObject.getAudioTracks().forEach((t) => {
        t.addEventListener('ended', onEnded);
      });
    };
    if (media.srcObject) {
      bind();
    } else {
      media.addEventListener('loadedmetadata', bind, { once: true });
    }
  }

  // Explicit signal for a dead transport: swml_transfer failures that leave
  // the far leg gone without a clean room.left/destroy still tank the
  // RTCPeerConnection's state, so this is the primary path (the media
  // watchdog above is the backstop for tracks-only symptoms).
  //
  // 'failed'/'closed' are terminal and act immediately. 'disconnected' is
  // transient -- a WiFi blip flips it every day on a perfectly healthy call
  // and it usually self-recovers within a few seconds -- so it only starts
  // an 8s recheck, torn down early if the state recovers or the call ends.
  _attachPeerWatchdog(session, epoch) {
    const pc = session && session.peer && session.peer.instance;
    if (!pc || typeof pc.addEventListener !== 'function') return;
    // The SDK can replace peer.instance during renegotiation (exactly the
    // swml_transfer case); only trust events from the instance the room
    // session is still actually using, not a stale one closing on its way out.
    const isCurrent = () => (this.roomSession && this.roomSession.peer
      && this.roomSession.peer.instance) === pc;
    const onChange = () => {
      if (epoch !== this._epoch || !isCurrent()) return;
      const cs = pc.connectionState;
      const ics = pc.iceConnectionState;
      const hardDead = cs === 'failed' || cs === 'closed' || ics === 'failed' || ics === 'closed';
      if (hardDead) {
        if (this._peerRecheckTimer) { clearTimeout(this._peerRecheckTimer); this._peerRecheckTimer = null; }
        this.handleDisconnect();
        return;
      }
      const transientDown = cs === 'disconnected' || ics === 'disconnected';
      if (this._peerRecheckTimer) { clearTimeout(this._peerRecheckTimer); this._peerRecheckTimer = null; }
      if (transientDown) {
        this._peerRecheckTimer = setTimeout(() => {
          this._peerRecheckTimer = null;
          if (epoch !== this._epoch || !isCurrent()) return;
          if (this._isPeerDead(pc)) this.handleDisconnect();
        }, 8000);
      }
      // Any other state (e.g. a recovery back to 'connected') just falls
      // through: the recheck above was already cleared.
    };
    pc.addEventListener('connectionstatechange', onChange);
    pc.addEventListener('iceconnectionstatechange', onChange);
  }

  buildDeviceRow() {
    if (this._deviceRow) return; // never duplicate the row on a stray re-entry
    const controls = this.statusEl.closest('.call-controls');
    if (!controls) return;

    const row = document.createElement('div');
    row.className = 'call-devices';

    const micWrap = document.createElement('span');
    micWrap.className = 'call-device';
    micWrap.hidden = true;
    const micSelect = document.createElement('select');
    micSelect.className = 'call-device-select';
    micSelect.setAttribute('aria-label', 'Microphone');
    micWrap.appendChild(micSelect);

    const spkWrap = document.createElement('span');
    spkWrap.className = 'call-device';
    spkWrap.hidden = true;
    const spkSelect = document.createElement('select');
    spkSelect.className = 'call-device-select';
    spkSelect.setAttribute('aria-label', 'Speaker');
    spkWrap.appendChild(spkSelect);

    const muteBtn = document.createElement('button');
    muteBtn.type = 'button';
    muteBtn.className = 'btn secondary call-mute';
    muteBtn.textContent = 'Mute';
    muteBtn.setAttribute('aria-pressed', 'false');

    row.appendChild(micWrap);
    row.appendChild(spkWrap);
    row.appendChild(muteBtn);
    controls.appendChild(row);

    this._deviceRow = row;
    this._micSelect = micSelect;
    this._spkSelect = spkSelect;
    this._muteBtn = muteBtn;
    this._muted = false;

    muteBtn.addEventListener('click', () => this.toggleMute());
    micSelect.addEventListener('change', () => this.switchMic(micSelect.value));
    spkSelect.addEventListener('change', () => this.switchSpeaker(spkSelect.value));

    this.populateDevices();
    this._devicechangeHandler = () => this.populateDevices();
    navigator.mediaDevices.addEventListener('devicechange', this._devicechangeHandler);
  }

  async populateDevices() {
    if (!this._deviceRow) return;
    let devices = [];
    try { devices = await navigator.mediaDevices.enumerateDevices(); }
    catch (e) { return; }
    if (!this._deviceRow) return; // torn down while enumerateDevices() was pending

    const fill = (select, wrap, kind, fallbackLabel) => {
      const list = devices.filter((d) => d.kind === kind && d.deviceId);
      if (!list.length) { wrap.hidden = true; return; }
      select.textContent = '';
      list.forEach((d, i) => {
        const opt = document.createElement('option');
        opt.value = d.deviceId;
        opt.textContent = d.label || `${fallbackLabel} ${i + 1}`;
        select.appendChild(opt);
      });
      wrap.hidden = false;
    };

    fill(this._micSelect, this._micSelect.parentElement, 'audioinput', 'Microphone');

    const sinkSupported = typeof HTMLMediaElement !== 'undefined'
      && typeof HTMLMediaElement.prototype.setSinkId === 'function';
    if (sinkSupported) {
      fill(this._spkSelect, this._spkSelect.parentElement, 'audiooutput', 'Speaker');
    } else {
      this._spkSelect.parentElement.hidden = true;
    }
  }

  async switchMic(deviceId) {
    if (!deviceId) return;
    try {
      if (this.roomSession && typeof this.roomSession.updateMicrophone === 'function') {
        await this.roomSession.updateMicrophone({ deviceId: { exact: deviceId } });
        this._reapplyMuteState();
        if (this._orb && typeof this._orb.updateLocalStream === 'function') {
          this._orb.updateLocalStream(this.roomSession.localStream || null);
        }
        return;
      }
      throw new Error('updateMicrophone unavailable');
    } catch (e) {
      // Fallback: capture the chosen mic ourselves and replace the outgoing
      // track on the RTCPeerConnection sender.
      try {
        const pc = this.roomSession && this.roomSession.peer && this.roomSession.peer.instance;
        if (!(pc && typeof pc.getSenders === 'function')) throw new Error('no peer connection');
        const media = await navigator.mediaDevices.getUserMedia({ audio: { deviceId: { exact: deviceId } } });
        const track = media.getAudioTracks()[0];
        const sender = pc.getSenders().find((s) => s.track && s.track.kind === 'audio');
        if (!sender) throw new Error('no audio sender');
        const old = sender.track;
        await sender.replaceTrack(track);
        if (old) { try { old.stop(); } catch (e2) { /* already stopped */ } }
        this._reapplyMuteState();
        if (this._orb && typeof this._orb.updateLocalStream === 'function') {
          this._orb.updateLocalStream(media);
        }
      } catch (e2) {
        console.error(e2);
      }
    }
  }

  // Re-apply the current mute state to the active local audio track(s) so a
  // muted user stays muted after switching microphones (device switches can
  // hand back an unmuted track by default).
  _reapplyMuteState() {
    this._applyMuteToTracks(this._muted);
  }

  switchSpeaker(deviceId) {
    if (!deviceId || !this._mediaEl || typeof this._mediaEl.setSinkId !== 'function') return;
    this._mediaEl.setSinkId(deviceId).catch((e) => console.error(e));
  }

  // Three sources, in order. `peer.localStream` is the one the reference
  // demos single out as the path that works (web/apps/santa/app.js:348) and
  // was the gap here: builds that expose the mic only there could not be
  // muted at all, because the lookup jumped straight from roomSession
  // .localStream to the peer connection's senders.
  getLocalAudioTracks() {
    if (this.roomSession && this.roomSession.localStream) {
      const tracks = this.roomSession.localStream.getAudioTracks();
      if (tracks.length) return tracks;
    }
    if (this.roomSession && this.roomSession.peer && this.roomSession.peer.localStream) {
      const tracks = this.roomSession.peer.localStream.getAudioTracks();
      if (tracks.length) return tracks;
    }
    const pc = this.roomSession && this.roomSession.peer && this.roomSession.peer.instance;
    if (pc && typeof pc.getSenders === 'function') {
      return pc.getSenders().filter((s) => s.track && s.track.kind === 'audio').map((s) => s.track);
    }
    return [];
  }

  // Returns whether it actually reached a track, so callers can avoid
  // reporting a mute that did not happen.
  _applyMuteToTracks(muted) {
    const tracks = this.getLocalAudioTracks();
    if (!tracks.length) return false;
    tracks.forEach((t) => { t.enabled = !muted; });
    return true;
  }

  toggleMute() {
    const next = !this._muted;
    const applied = this._applyMuteToTracks(next);
    if (!applied) {
      // Never flip the label on a mute that did not take: a button reading
      // "Unmute" over a live microphone is worse than no button at all.
      this.updateStatus('error', 'Could not mute the microphone.');
      return;
    }
    this._muted = next;
    if (this._muteBtn) {
      this._muteBtn.textContent = this._muted ? 'Unmute' : 'Mute';
      this._muteBtn.setAttribute('aria-pressed', String(this._muted));
      this._muteBtn.classList.toggle('is-muted', this._muted);
    }
  }

  teardownDeviceRow() {
    if (this._devicechangeHandler) {
      navigator.mediaDevices.removeEventListener('devicechange', this._devicechangeHandler);
      this._devicechangeHandler = null;
    }
    if (this._mediaObserver) {
      this._mediaObserver.disconnect();
      this._mediaObserver = null;
    }
    if (this._deviceRow && this._deviceRow.parentNode) {
      this._deviceRow.parentNode.removeChild(this._deviceRow);
    }
    this._deviceRow = null;
    this._micSelect = null;
    this._spkSelect = null;
    this._muteBtn = null;
    this._mediaEl = null;
    this._muted = false;
  }

  handleUserEvent(params) {
    let e = params;
    if (e && e.params) e = e.params;
    if (e && e.event) e = e.event;
    if (!e || typeof e.type !== 'string') return;
    this.onEvent(e);
    try { if (window.__toolConsole) window.__toolConsole.handleEvent(e); }
    catch (err) { console.error(err); }
    try { if (window.__drawerConsole) window.__drawerConsole.handleEvent(e); }
    catch (err) { console.error(err); }
  }

  updateStatus(state, text) {
    this.statusEl.className = `status ${state}`;
    this.statusEl.querySelector('.status-text').textContent = text;
  }

  updateButtons() {
    this.connectBtn.disabled = this.isConnected || this.inFlight;
    // Hang up stays available the moment a call attempt begins, so a
    // connecting call can always be cancelled, no ghost calls.
    this.disconnectBtn.disabled = !(this.isConnected || this.inFlight);
  }
}

window.ShowcaseCall = ShowcaseCall;
