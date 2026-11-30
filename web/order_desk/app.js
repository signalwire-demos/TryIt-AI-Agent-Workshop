// Order Desk: one agent, two channels, and the switch between them on this
// page. State: idle -> chatting -> switching -> on_call -> switching -> ...
// The server holds the only durable state (facts, captured legs); this
// module only sequences the two transports and draws the Thread card.
(function () {
  const KEY = 'order_desk';

  function api(path) { return '/api/chat/' + KEY + path; }

  async function post(path, body) {
    const r = await fetch(api(path), { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    if (!r.ok) throw new Error(path + ' ' + r.status);
    return r.json();
  }

  function init(mount) {
    const chatMount = mount.querySelector('#od-chat');
    const continueBtn = mount.querySelector('#od-continue-voice');
    const switchBtn = mount.querySelector('#od-switch-chat');
    const thread = mount.querySelector('#od-thread');
    const statusEl = mount.querySelector('#status');
    const orbStage = mount.querySelector('#orb-stage');
    let root = null;
    let state = 'idle';
    let destroyed = false;

    const legs = []; // {medium, lines: [{role, text}]}
    function currentLeg(medium) {
      const last = legs[legs.length - 1];
      if (last && last.medium === medium) return last;
      const leg = { medium, lines: [] };
      legs.push(leg);
      return leg;
    }
    function drawThread() {
      thread.textContent = '';
      if (!legs.length) {
        const p = document.createElement('p'); p.className = 'bobbys-empty';
        p.textContent = 'Each leg of the conversation appears here with how it happened.';
        thread.append(p); return;
      }
      for (const leg of legs) {
        const h = document.createElement('div'); h.className = 'od-leg-head';
        const badge = document.createElement('span'); badge.className = 'od-badge od-badge-' + leg.medium;
        badge.textContent = leg.medium === 'chat' ? 'by text' : 'by voice';
        h.append(badge); thread.append(h);
        for (const line of leg.lines) {
          const p = document.createElement('p'); p.className = 'od-line od-line-' + line.role;
          p.textContent = (line.role === 'user' ? 'You: ' : 'Agent: ') + line.text;
          thread.append(p);
        }
      }
      thread.scrollTop = thread.scrollHeight;
    }

    function setState(next) {
      state = next;
      mount.dataset.odState = next;
      continueBtn.disabled = next !== 'chatting';
      switchBtn.hidden = next !== 'on_call';
      // The composer stays off while a voice leg is live or the page is
      // mid-switch, since a message typed then would either race the call
      // or land on a leg that is about to end.
      const composerOff = next === 'on_call' || next === 'switching';
      panel.input.disabled = composerOff;
      if (panel.sendBtn) panel.sendBtn.disabled = composerOff || !panel.input.value.trim();
    }

    // Set once a voice leg has connected in this page session. A chat start
    // that happens after that (the panel's own lazy start on composer
    // focus/send, not only the explicit "Switch to chat" button) still needs
    // to carry the session root, or the new leg opens blind to what the call
    // established.
    let voiceHappened = false;

    const panel = new window.ChatPanel({
      agentKey: KEY, mount: chatMount
    });
    // Mirror the panel's bubbles into the thread. ChatPanel renders via
    // _bubble(role, text); wrap it rather than fork the panel.
    const origBubble = panel._bubble.bind(panel);
    panel._bubble = function (role, text) {
      origBubble(role, text);
      if (role === 'user' || role === 'assistant') {
        currentLeg('chat').lines.push({ role, text });
        drawThread();
      }
      if (state === 'idle') setState('chatting');
    };
    // ChatPanel.start() always posts an empty /start body (see
    // web/chat-panel.js). Wrap it the same way _bubble is wrapped: once a
    // voice leg has happened, any start (composer focus/send, not only the
    // "Switch to chat" button) posts {handoff: root} instead, mirroring
    // callToChat() below.
    const origStart = panel.start.bind(panel);
    panel.start = async function () {
      if (!voiceHappened) return origStart();
      if (panel.started || panel.busy || panel.destroyed) return;
      if (panel._replayDone) await panel._replayDone;
      if (panel.started || panel.busy || panel.destroyed) return;
      panel._setBusy(true);
      try {
        await ensureRoot();
        if (destroyed) return;
        const data = await post('/start', { handoff: root });
        if (destroyed) return;
        panel.started = true;
        if (panel.destroyed) return;
        if (data.greeting) panel._bubble('assistant', data.greeting);
      } catch (e) {
        if (!panel.destroyed) panel._notice('Chat is unavailable right now.');
      } finally {
        if (!panel.destroyed) panel._setBusy(false);
      }
    };

    // web/orb.js's CallOrb.constructor takes the stage ELEMENT; built here,
    // before the call, the same way web/sidecar/app.js does, so the call's
    // onStateChange closure below can reference it.
    const orb = orbStage && window.CallOrb ? new window.CallOrb(orbStage) : null;

    // ShowcaseCall.onStateChange fires 'connecting' | 'live' | 'idle' (see
    // web/showcase-call.js), not 'connected'/'disconnected' -- the brief's
    // draft used the latter pair, which never fires, so the call side never
    // reacted to its own lifecycle. Wired to the real names below.
    const call = new window.ShowcaseCall({
      experience: KEY,
      videoContainer: mount.querySelector('#video-container'),
      connectBtn: mount.querySelector('#connect-btn'),
      disconnectBtn: mount.querySelector('#disconnect-btn'),
      statusEl,
      video: false,
      placeholderHtml: '',
      connectedText: 'On the call',
      onStateChange(s) {
        if (s === 'live') { voiceHappened = true; currentLeg('voice'); drawThread(); setState('on_call'); }
        if (s === 'idle' && state === 'on_call') { setState('idle'); appendVoiceSummary(); }
        if (orb) {
          orb.setState(s);
          if (s === 'live' && call.roomSession) {
            orb.attachMedia(call.roomSession.remoteStream, call.roomSession.localStream);
          }
        }
      },
      // ShowcaseCall.handleUserEvent() already calls this.onEvent(e) for
      // every user_event before forwarding the same event to
      // window.__toolConsole/__drawerConsole itself (see
      // web/showcase-call.js:handleUserEvent). That means the governance
      // console lights up on its own; this hook only needs to react to the
      // continue_in_chat tool's handoff event, so there is no need to wrap
      // or replace the global console the way the brief's draft did.
      onEvent(ev) {
        // Guard both branches: a user_event can still land after destroy()
        // has torn this module's listeners down (e.g. a demo switch racing
        // the handoff event's arrival), and neither branch below should act
        // on a mount that is already gone.
        if (destroyed) return;
        if (ev && ev.type === 'handoff' && ev.to === 'chat') callToChat();
        if (destroyed) return;
        if (ev && ev.type === 'tool_activity' && state === 'on_call' && Array.isArray(ev.say)) {
          for (const s of ev.say) currentLeg('voice').lines.push({ role: 'assistant', text: String(s) });
          drawThread();
        }
      }
    });
    // ShowcaseCall.bindOrb(orb) takes the CallOrb INSTANCE (see
    // web/showcase-call.js:bindOrb), not the stage element as the brief's
    // draft passed. Wired the same way web/sidecar/app.js does.
    if (orb) {
      orb.bind({ onCall: call.connect, onHangup: call.disconnect });
      if (call.bindOrb) call.bindOrb(orb);
    }

    // What the voice leg actually said. `lookup_order` emits no `say`
    // action, so the ordinary voice leg (visitor asks about an order, agent
    // answers) contributes no line to the Thread through the tool_activity
    // path and the leg would show as a bare badge. The agent sets a post
    // prompt, and the post-prompt webhook writes the summary onto the Call
    // row, so /api/calls/latest is where that leg's content lives. The
    // webhook lands a moment after hangup, hence the short retry (same
    // shape as web/concierge.js's pollCaptured).
    async function appendVoiceSummary() {
      const leg = legs[legs.length - 1];
      if (!leg || leg.medium !== 'voice') return;
      for (let attempt = 0; attempt < 3; attempt++) {
        let data = null;
        try {
          const r = await fetch('/api/calls/latest?experience=' + KEY,
                                { credentials: 'same-origin' });
          data = r.ok ? await r.json() : null;
        } catch (e) { data = null; }
        if (destroyed) return;
        const summary = data && typeof data.summary === 'string' ? data.summary.trim() : '';
        if (summary) {
          leg.lines.push({ role: 'assistant', text: 'Summary: ' + summary });
          drawThread();
          return;
        }
        await new Promise((res) => setTimeout(res, 2500));
        if (destroyed) return;
      }
    }

    async function ensureRoot() {
      if (root) return root;
      const r = await fetch(api('/root'), { credentials: 'same-origin' });
      root = (await r.json()).root;
      // ShowcaseCall.connect is bound in its own constructor before this
      // module ever sees the instance (`this.connect = this.connect.bind(this)`
      // in web/showcase-call.js), so reassigning call.connect (as the brief's
      // draft did) would not change what the connect button or the orb call
      // on click -- both captured the original bound function already.
      // ShowcaseCall.userVariables is a plain object merged into the dial on
      // every connect() (button click, orb click, or programmatic), so
      // mutating it here reaches every path instead of only a wrapped one.
      call.userVariables.handoff_root = root;
      return root;
    }

    // Every voice leg from this page carries the session root, so facts
    // learned by text are known on the call even if the visitor calls first.
    // Fetch it eagerly so even a first-touch "Call the order desk" click
    // (no prior chat) already carries it.
    ensureRoot().catch(() => {});

    async function chatToCall() {
      if (state !== 'chatting') return;
      setState('switching');
      try {
        const out = await post('/end', { capture: true });
        root = out.root;
        call.userVariables.handoff_root = root;
        panel.started = false;
        await call.connect();
        // ShowcaseCall.connect() swallows its own errors (token/dial
        // failures resolve, not reject -- it tears itself down via
        // handleDisconnect() internally). Without this check a failed dial
        // left the page stuck in 'switching' forever, since only a thrown
        // error reaches the catch below.
        if (!call.isConnected) setState('idle');
      } catch (e) {
        setState('chatting');
      }
    }

    async function callToChat() {
      // Only chatting is excluded: idle is a valid start too, since the
      // continue_in_chat handoff user_event can arrive after room.left has
      // already moved the page to idle (the SWML hangup and the browser's
      // own room-left teardown race the handoff event over the wire).
      if (state === 'chatting') return;
      if (destroyed) return;
      setState('switching');
      try { call.disconnect(); } catch (e) {}
      if (destroyed) return;
      try {
        await ensureRoot();
        if (destroyed) return;
        const out = await post('/start', { handoff: root });
        if (destroyed) return;
        panel.started = true;
        if (out.greeting) panel._bubble('assistant', out.greeting);
        setState('chatting');
        panel.input.focus();
      } catch (e) {
        if (!destroyed) setState('idle');
      }
    }

    continueBtn.addEventListener('click', chatToCall);
    switchBtn.addEventListener('click', callToChat);
    setState('idle');

    return {
      destroy() {
        destroyed = true;
        try { if (panel.started) panel.end(); } catch (e) {}
        try { panel.destroy(); } catch (e) {}
        try { call.destroy(); } catch (e) {}
        if (orb) orb.detach();
        continueBtn.removeEventListener('click', chatToCall);
        switchBtn.removeEventListener('click', callToChat);
      }
    };
  }

  window.SHOWCASE_DEMOS = window.SHOWCASE_DEMOS || {};
  window.SHOWCASE_DEMOS["order_desk"] = { init };
})();
