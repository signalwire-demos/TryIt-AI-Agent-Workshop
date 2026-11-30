// Live Tools Console: renders tool_activity events as an animated feed of
// "model asked / code governed / result" cards. Fed by showcase-call.js's
// handleUserEvent forward, so it lights up on every demo without per-demo
// wiring. All event-derived text goes through textContent, never innerHTML,
// since tool args/results are agent-sourced.
class ToolConsole {
  constructor(feedEl) {
    this.feed = feedEl || document.getElementById('console-feed');
    this.catalog = document.getElementById('console-catalog');
    this.stepEl = document.getElementById('console-step');
    // The glow lives on the ancestor `.console` card (the sticky governance
    // console in a native partial); the drawer's feed has no such ancestor.
    this.consoleEl = this.feed ? this.feed.closest('.console') : null;
    this.max = 20;
    this._glowTimer = null;
  }

  sourceFor(name) {
    const li = document.querySelector(`.console-tool[data-tool="${CSS.escape(name)}"] .console-code pre code`);
    return li ? li.textContent : '';
  }

  handleEvent(e) {
    if (!e || e.type !== 'tool_activity' || !this.feed) return;
    if (this.catalog) this.catalog.hidden = true;
    this.feed.hidden = false;
    this._pulse();
    if (this.stepEl) {
      if (e.step) {
        this.stepEl.hidden = false;
        this.stepEl.textContent = 'Now in: ' + e.step;
      } else {
        this.stepEl.hidden = true;  // clear a stale step if a later call has none
      }
    }

    const card = document.createElement('div');
    card.className = 'tool-card';

    // model asked — the tool name stays one unbroken token, and each argument
    // gets its own row. Serialising the whole call into a single JSON string
    // meant a narrow column broke it mid-token into unreadable fragments.
    const ask = document.createElement('div'); ask.className = 'beat beat-ask';
    ask.append(this._label('the model asked'));
    const args = (e.args && typeof e.args === 'object' && !Array.isArray(e.args)) ? e.args : {};
    const keys = Object.keys(args);
    const call = document.createElement('code');
    call.textContent = e.name + (keys.length ? '(…)' : '()');
    ask.append(call);
    if (keys.length) {
      const dl = document.createElement('dl'); dl.className = 'beat-args';
      for (const k of keys) {
        const dt = document.createElement('dt'); dt.textContent = k;
        const v = args[k];
        const dd = document.createElement('dd');
        dd.textContent = typeof v === 'string' ? v : JSON.stringify(v);
        dl.append(dt, dd);
      }
      ask.append(dl);
    }

    // code governed — the long-form pitch already sits in the console header,
    // so repeating it verbatim on all 20 cards was noise, not information.
    const gov = document.createElement('div'); gov.className = 'beat beat-gov';
    gov.append(this._label('your code governed'));
    const gtext = document.createElement('p');
    gtext.className = 'beat-gov-note';
    gtext.textContent = 'Deterministic code decided this outcome.';
    gov.append(gtext);
    const src = this.sourceFor(e.name);
    if (src) {
      const det = document.createElement('details');
      const sum = document.createElement('summary'); sum.textContent = 'view code';
      const pre = document.createElement('pre'); const c = document.createElement('code');
      c.textContent = src; pre.append(c); det.append(sum, pre); gov.append(det);
    }

    // result
    const res = document.createElement('div'); res.className = 'beat beat-res';
    res.append(this._label('the result'));
    const rtext = document.createElement('p'); rtext.textContent = e.result || '(no spoken result)';
    res.append(rtext);

    card.append(ask, gov, res);
    this.feed.prepend(card);
    while (this.feed.children.length > this.max) this.feed.lastChild.remove();
  }

  _label(text) {
    const s = document.createElement('span'); s.className = 'beat-label';
    s.textContent = text; return s;
  }

  // Brief pulse of the sw-blue glow so the sticky console visibly reacts
  // when the model's request lands and code takes over.
  _pulse() {
    if (!this.consoleEl) return;
    clearTimeout(this._glowTimer);
    this.consoleEl.classList.add('is-live');
    this._glowTimer = setTimeout(() => this.consoleEl.classList.remove('is-live'), 1200);
  }
}
window.ToolConsole = ToolConsole;
// Auto-construct against #console-feed at load. Standalone experience pages
// (templates/concierge.html, sidecar.html, veronica.html, assistant.html)
// load console.js WITHOUT shell.js, so this is the only thing that wires up
// their governance console / spotlight tour. In the shell, shell.js
// immediately overwrites window.__toolConsole with its own bindings, so
// this instance is short-lived there and harmless.
window.__toolConsole = new ToolConsole();
