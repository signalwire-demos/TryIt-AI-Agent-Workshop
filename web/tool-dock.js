// Tool dock: the Tools drawer, rebuilt as a code dock.
//
// Replaces the three-column card in the drawer. The card injected a whole
// handler into a ~100px column with no pre styling, so the code was clipped
// mid-token and unreadable. Here the arguments and the output lead, because
// they are what the demo is actually arguing, and the source sits underneath,
// collapsed, at the drawer's full width with the running function highlighted.
//
// All event-derived text goes through textContent. Tool arguments, results and
// spoken lines are agent-sourced and must never be parsed as markup.
class ToolDock {
  constructor(root) {
    this.root = root;
    this.calls = [];
    this.selected = 0;
    this.max = 20;
    this.tools = {};            // name -> {source, def_line}
    this.experience = null;
    // Sticky across calls: someone who opened the code wants it to stay open
    // as the next tool fires, which is the whole point of a dock.
    this.codeOpen = false;
    this._build();
  }

  _build() {
    if (!this.root) return;
    this.root.replaceChildren();
    this.root.classList.add('dock');

    this.list = document.createElement('ol');
    this.list.className = 'dock-list';

    this.empty = document.createElement('p');
    this.empty.className = 'tools-drawer-empty';
    this.empty.textContent = 'Start a call — tool calls appear here as they run.';

    this.detail = document.createElement('div');
    this.detail.className = 'dock-detail';
    this.detail.hidden = true;

    this.root.append(this.empty, this.list, this.detail);
  }

  /** Load the running experience's real tool source. */
  setExperience(key) {
    if (!key || key === this.experience) return;
    this.experience = key;
    this.tools = {};
    fetch('/api/experiences/' + encodeURIComponent(key) + '/tools')
      .then((r) => (r.ok ? r.json() : null))
      .then((body) => {
        if (!body || !Array.isArray(body.tools)) return;
        body.tools.forEach((t) => { this.tools[t.name] = t; });
        // A call may already be selected; re-render so its code appears.
        if (this.calls.length) this._renderDetail();
      })
      .catch(() => { /* the dock still works on args and output alone */ });
  }

  handleEvent(e) {
    if (!e || e.type !== 'tool_activity' || !this.root) return;
    this.calls.unshift({
      name: e.name || 'tool',
      args: (e.args && typeof e.args === 'object' && !Array.isArray(e.args)) ? e.args : {},
      result: e.result || '',
      say: Array.isArray(e.say) ? e.say : [],
      step: e.step || '',
      at: new Date(),
    });
    if (this.calls.length > this.max) this.calls.length = this.max;
    // A firing tool selects itself: the live call is what you want to watch.
    this.selected = 0;
    this.empty.hidden = true;
    this._renderList();
    this._renderDetail();
  }

  clear() {
    this.calls = [];
    this.selected = 0;
    this.list.replaceChildren();
    this.detail.hidden = true;
    this.empty.hidden = false;
  }

  _renderList() {
    this.list.replaceChildren();
    this.calls.forEach((call, i) => {
      const li = document.createElement('li');
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'dock-row' + (i === this.selected ? ' is-active' : '');
      row.setAttribute('aria-pressed', String(i === this.selected));

      const name = document.createElement('span');
      name.className = 'dock-row-name';
      name.textContent = call.name;

      const hint = document.createElement('span');
      hint.className = 'dock-row-hint';
      hint.textContent = ToolDock._firstArg(call.args);

      const mark = document.createElement('span');
      mark.className = 'dock-row-mark';
      // A say is what the caller actually heard, so flag it in the list too.
      mark.textContent = call.say.length ? '♪' : '✓';
      if (call.say.length) mark.classList.add('is-say');

      row.append(name, hint, mark);
      row.addEventListener('click', () => {
        this.selected = i;
        this._renderList();
        this._renderDetail();
      });
      li.append(row);
      this.list.append(li);
    });
  }

  _renderDetail() {
    const call = this.calls[this.selected];
    if (!call) { this.detail.hidden = true; return; }
    this.detail.hidden = false;
    this.detail.replaceChildren();

    // ---- arguments: what the model asked for ----
    const keys = Object.keys(call.args);
    if (keys.length) {
      this.detail.append(ToolDock._label('the model passed', 'ask'));
      const dl = document.createElement('dl');
      dl.className = 'dock-args';
      keys.forEach((k) => {
        const dt = document.createElement('dt');
        dt.textContent = k;
        const dd = document.createElement('dd');
        const v = call.args[k];
        dd.textContent = typeof v === 'string' ? v : JSON.stringify(v);
        dl.append(dt, dd);
      });
      this.detail.append(dl);
    }

    // ---- what the caller heard: the say, given its own weight ----
    if (call.say.length) {
      this.detail.append(ToolDock._label('the caller heard', 'say'));
      call.say.forEach((line) => {
        const p = document.createElement('p');
        p.className = 'dock-say';
        p.textContent = line;
        this.detail.append(p);
      });
    }

    // ---- the returned response ----
    if (call.result) {
      this.detail.append(ToolDock._label(
        call.say.length ? 'returned to the model' : 'the result', 'res'));
      const p = document.createElement('p');
      p.className = 'dock-result';
      p.textContent = call.result;
      this.detail.append(p);
    }

    // ---- the code, collapsed, with the running function highlighted ----
    const tool = this.tools[call.name];
    if (tool && tool.source) {
      const det = document.createElement('details');
      det.className = 'dock-code';
      det.open = this.codeOpen;
      det.addEventListener('toggle', () => { this.codeOpen = det.open; });

      const sum = document.createElement('summary');
      sum.textContent = 'the code that decided it';
      det.append(sum);
      det.append(ToolDock._sourceBlock(tool));
      this.detail.append(det);
    }
  }

  /** Numbered source with the handler's def line marked. */
  static _sourceBlock(tool) {
    const wrap = document.createElement('div');
    wrap.className = 'dock-src';
    const pre = document.createElement('pre');
    tool.source.split('\n').forEach((line, i) => {
      const row = document.createElement('div');
      row.className = 'dock-src-line' + (i === tool.def_line ? ' is-hit' : '');
      const gutter = document.createElement('span');
      gutter.className = 'dock-src-n';
      gutter.textContent = String(i + 1);
      const code = document.createElement('span');
      code.className = 'dock-src-t';
      code.textContent = line;
      row.append(gutter, code);
      pre.append(row);
    });
    wrap.append(pre);
    return wrap;
  }

  static _label(text, kind) {
    const s = document.createElement('span');
    s.className = 'dock-label is-' + kind;
    s.textContent = text;
    return s;
  }

  /** The single most useful argument value for a one-line row. */
  static _firstArg(args) {
    const keys = Object.keys(args);
    if (!keys.length) return '';
    const v = args[keys[0]];
    const text = typeof v === 'string' ? v : JSON.stringify(v);
    return text.length > 28 ? text.slice(0, 27) + '…' : text;
  }
}
window.ToolDock = ToolDock;
