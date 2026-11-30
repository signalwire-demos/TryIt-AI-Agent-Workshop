// Scripted replay engine for spotlight tours. Plays an array of conversation
// turns into a bubble feed and injects each turn's tool call into the Live
// Tools Console via window.__toolConsole.handleEvent, so the same 3-beat
// "model asked / code governed / result" cards animate as on live demos.
// No calls, no network: this is an honest, labeled walkthrough.
(function () {
  const PACE = { agent: 2400, user: 1600 };

  class SpotlightPlayer {
    constructor(mount, turns) {
      this.turns = turns;
      this.idx = 0;
      this.timer = null;
      this.feed = mount.querySelector('[data-replay-feed]');
      this.playBtn = mount.querySelector('[data-replay-play]');
      this.stepBtn = mount.querySelector('[data-replay-step]');
      this.resetBtn = mount.querySelector('[data-replay-reset]');
      this._onPlay = () => (this.timer ? this.pause() : this.play());
      this._onStep = () => { this.pause(); this.advance(); };
      this._onReset = () => this.reset();
      this.playBtn.addEventListener('click', this._onPlay);
      this.stepBtn.addEventListener('click', this._onStep);
      this.resetBtn.addEventListener('click', this._onReset);
    }

    play() {
      if (this.idx >= this.turns.length) this.reset();
      this.playBtn.textContent = 'Pause';
      this._tick(0);
    }

    _tick(delay) {
      this.timer = setTimeout(() => {
        this.advance();
        if (this.idx < this.turns.length) {
          this._tick(PACE[this.turns[this.idx].who] || 2000);
        } else {
          this.pause();
        }
      }, delay);
    }

    advance() {
      if (this.idx >= this.turns.length) return;
      const t = this.turns[this.idx++];
      const b = document.createElement('div');
      b.className = 'replay-bubble ' + t.who;
      const who = document.createElement('span');
      who.className = 'replay-who';
      who.textContent = t.who === 'agent' ? 'Agent' : 'Caller';
      const p = document.createElement('p');
      p.textContent = t.text;
      b.append(who, p);
      this.feed.append(b);
      this.feed.scrollTop = this.feed.scrollHeight;
      if (t.tool) {
        const beat = {
          type: 'tool_activity',
          name: t.tool.name,
          args: t.tool.args || {},
          result: t.tool.result || '',
          step: t.tool.step,
        };
        if (window.__toolConsole) window.__toolConsole.handleEvent(beat);
        // Also feed the global Event Log so it fills during veronica/assistant
        // tours, not just this spotlight's own tool console. Independent of
        // __toolConsole's presence — the drawer can exist on pages that don't
        // mount a spotlight-local tool console.
        try { if (window.__drawerConsole) window.__drawerConsole.handleEvent(beat); } catch (err) { /* drawer console optional */ }
      }
    }

    pause() {
      clearTimeout(this.timer);
      this.timer = null;
      if (this.playBtn) this.playBtn.textContent = this.idx >= this.turns.length ? 'Replay' : 'Play';
    }

    reset() {
      this.pause();
      this.idx = 0;
      this.feed.replaceChildren();
      this.playBtn.textContent = 'Play';
    }

    destroy() {
      this.pause();
      this.playBtn.removeEventListener('click', this._onPlay);
      this.stepBtn.removeEventListener('click', this._onStep);
      this.resetBtn.removeEventListener('click', this._onReset);
    }
  }

  window.SpotlightPlayer = SpotlightPlayer;
})();
