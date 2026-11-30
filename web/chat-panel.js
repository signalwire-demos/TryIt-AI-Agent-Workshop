// ChatPanel: the chat sibling of ShowcaseCall. Talks to /api/chat/<key>/*,
// renders a transcript, and forwards returned user_events to the same
// consoles showcase-call.js feeds during calls, so the governance console
// lights up in chat too. All agent-sourced text goes through textContent.
//
// Conversation lifecycle: start() is LAZY (first composer focus or first
// send) because the greeting is a billed model turn — a panel that starts
// on page load bills one turn per visit. destroy() only unbinds; the
// conversation survives a demo switch (replay() restores it) and the
// server's 15-minute idle timeout is what ends an abandoned one.
class ChatPanel {
  constructor(opts) {
    this.key = opts.agentKey;
    this.root = opts.mount;
    this.onEvent = opts.onEvent || null;
    this.transcript = this.root.querySelector('[data-chat-transcript]');
    this.form = this.root.querySelector('[data-chat-composer]');
    this.input = this.root.querySelector('[data-chat-input]');
    this.sendBtn = this.root.querySelector('[data-chat-send]');
    this.busy = false;
    this.started = false;
    this.destroyed = false;
    this._thinkingEl = null;
    this._submit = (e) => { e.preventDefault(); this.send(); };
    this._focus = () => { this.start(); };
    this._input = () => { this._syncSendDisabled(); };
    this.form.addEventListener('submit', this._submit);
    this.input.addEventListener('focus', this._focus, { once: true });
    this.input.addEventListener('input', this._input);
    this._syncSendDisabled();
    // Best-effort "actually end the conversation" when the tab is closed
    // or navigated away from -- sendBeacon needs no response handling and
    // fires reliably during unload, unlike a normal fetch(). Guarded on
    // started: an unstarted panel has no upstream conversation to end.
    this._pagehide = () => {
      if (this.started && !this.destroyed) {
        try { navigator.sendBeacon(this._api('end'), new Blob()); } catch (e) {}
      }
    };
    window.addEventListener('pagehide', this._pagehide);
    this._replayDone = this.replay();
  }

  _api(path) {
    return '/api/chat/' + encodeURIComponent(this.key) + '/' + path;
  }

  async _post(path, body) {
    const r = await fetch(this._api(path), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const err = new Error((data && data.detail) || 'chat error');
      err.status = r.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  async replay() {
    // Best-effort restore after a shell demo-switch remount.
    try {
      const r = await fetch(this._api('log'));
      if (!r.ok) return;
      const data = await r.json();
      if (this.destroyed) return;
      if (data.active && data.messages && data.messages.length) {
        this.started = true;
        for (const m of data.messages) this._bubble(m.role, m.content);
      }
    } catch (e) { /* replay is decoration, not a failure */ }
  }

  async start() {
    if (this.started || this.busy || this.destroyed) return;
    // A focus/send race with the in-flight replay() GET must not fire a
    // second, billed /start: wait for replay to settle and re-check state
    // it may have just set (this.started, or a destroy() mid-flight).
    if (this._replayDone) await this._replayDone;
    if (this.started || this.busy || this.destroyed) return;
    this._setBusy(true);
    try {
      const data = await this._post('start');
      this.started = true;
      if (this.destroyed) return;
      if (data.greeting) this._bubble('assistant', data.greeting);
    } catch (e) {
      if (this.destroyed) return;
      this._notice((e.data && e.data.detail && String(e.data.detail)) ||
                   'Chat is unavailable right now.');
    } finally {
      if (!this.destroyed) this._setBusy(false);
    }
  }

  async send() {
    const text = (this.input.value || '').trim();
    if (!text || this.busy || this.destroyed) return;
    if (!this.started) {
      await this.start();
      // start() may finish after a destroy()/reset() mid-flight (e.g. the
      // shell chat drawer switched to a different agent) -- re-check both,
      // or a stale reply/notice would land in whatever now owns this DOM.
      if (this.destroyed || !this.started) return; // torn down, or start failed; notice already shown
    }
    this.input.value = '';
    this._bubble('user', text);
    this._setBusy(true, { thinking: true });
    try {
      const data = await this._post('message', { message: text });
      if (this.destroyed) return;
      if (data.resumed_fresh) {
        this._notice('That conversation expired, so this starts a fresh one.');
      }
      this._bubble('assistant', data.reply || '…');
      for (const ev of data.events || []) this._forward(ev);
    } catch (e) {
      if (this.destroyed) return;
      if (e.status === 409) {
        this._notice('One message at a time. The agent is still answering.');
      } else if (e.status === 429) {
        this._notice((e.data && e.data.detail) || 'Chat limit reached for now.');
      } else {
        this._notice('That message failed. Try again.');
      }
    } finally {
      if (!this.destroyed) this._setBusy(false);
    }
  }

  async end() {
    if (!this.started) return;
    this.started = false;
    try { await this._post('end'); } catch (e) { /* already gone is fine */ }
  }

  _forward(ev) {
    try {
      if (this.onEvent) this.onEvent(ev);
      if (window.__toolConsole) window.__toolConsole.handleEvent(ev);
      if (window.__drawerConsole) window.__drawerConsole.handleEvent(ev);
    } catch (e) { /* console forwarding must never break the chat */ }
  }

  _bubble(role, text) {
    const div = document.createElement('div');
    div.className = 'chat-bubble ' + (role === 'user' ? 'chat-user' : 'chat-assistant');
    div.textContent = text;
    this.transcript.append(div);
    this.transcript.scrollTop = this.transcript.scrollHeight;
  }

  _notice(text) {
    const div = document.createElement('div');
    div.className = 'chat-notice';
    div.textContent = text;
    this.transcript.append(div);
    this.transcript.scrollTop = this.transcript.scrollHeight;
  }

  _syncSendDisabled() {
    const value = this.input && this.input.value.trim();
    if (this.sendBtn) this.sendBtn.disabled = this.busy || !value;
  }

  _setBusy(v, opts) {
    this.busy = v;
    if (v) {
      if (this.sendBtn) this.sendBtn.disabled = true;
      // The thinking indicator only belongs to a visitor's own turn -- the
      // lazy greeting fetch in start() is also a busy window, but showing
      // "Answering…" before the visitor has asked anything is dishonest.
      // Callers that are answering a message opt in with { thinking: true }.
      if (opts && opts.thinking) {
        // A transient "still working" notice while a turn is in flight --
        // removed by reference (never a class sweep) so overlapping panels
        // can never clobber each other's indicator. It lands after any
        // reply bubble already in the transcript and before the next one.
        const el = document.createElement('div');
        el.className = 'chat-thinking';
        el.setAttribute('aria-hidden', 'true');
        el.textContent = 'Answering…';
        this.transcript.append(el);
        this.transcript.scrollTop = this.transcript.scrollHeight;
        this._thinkingEl = el;
      }
    } else {
      // Runs in the caller's `finally`, after the reply bubble (or notice)
      // for this turn has already landed -- remove-by-reference keeps the
      // ordering correct even if another panel's indicator is also live.
      if (this._thinkingEl) {
        this._thinkingEl.remove();
        this._thinkingEl = null;
      }
      this._syncSendDisabled();
    }
    // The input stays ENABLED while busy. Disabling it here used to eat
    // everything a visitor typed during the lazy start() round trip: first
    // focus fired start(), the field went disabled under their fingers, and
    // 1-2s of keystrokes (plus the Enter) vanished. send()'s busy guard
    // already prevents a double post; an Enter during busy just leaves the
    // text in the field for the next attempt.
    // Re-enable means the visitor's turn again -- put the caret back so
    // the next message doesn't need a click first.
    if (!v && this.input) this.input.focus();
  }

  destroy() {
    this.destroyed = true;
    this.form.removeEventListener('submit', this._submit);
    this.input.removeEventListener('focus', this._focus);
    this.input.removeEventListener('input', this._input);
    window.removeEventListener('pagehide', this._pagehide);
  }
}
window.ChatPanel = ChatPanel;
