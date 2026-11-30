// Workshop help card for /staging. Vanilla JS, no dependencies.
//   HelpPanel.mount(rootEl, {step, chips: [...], onVoice, onVideo}) ->
//     {open, close, setStep(step, chips, peek), setCallState(state, mode), callArea}
// Talks only to /api/help/{chat,history}. Nothing is sent to /chat until the
// first message (the conversation is created lazily on the server). All agent text is
// written with textContent; links become anchors only for validated https: URLs.
(function () {
  'use strict';

  var URL_RE = /https?:\/\/[^\s<>"']+/g;
  var DOCS_HOSTS = ['signalwire.com', 'developer.signalwire.com'];

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function safeUrl(raw) {
    try {
      var u = new URL(raw);
      return u.protocol === 'https:' && !u.username && !u.password ? u : null;
    } catch (e) { return null; }
  }

  function isDocsHost(host) {
    return DOCS_HOSTS.some(function (h) { return host === h || host.endsWith('.' + h); });
  }

  // Fill `node` with `text`, turning validated https URLs into anchors.
  function renderText(node, text) {
    var last = 0, m;
    URL_RE.lastIndex = 0;
    while ((m = URL_RE.exec(text))) {
      var raw = m[0].replace(/[.,;:!?)\]]+$/, '');
      var u = safeUrl(raw);
      if (!u) continue;
      node.appendChild(document.createTextNode(text.slice(last, m.index)));
      if (isDocsHost(u.hostname)) node.appendChild(el('span', 'hp-docs-label', 'docs '));
      var a = el('a', 'hp-link', raw);
      a.href = u.href;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      node.appendChild(a);
      last = m.index + raw.length;
      URL_RE.lastIndex = last;
    }
    node.appendChild(document.createTextNode(text.slice(last)));
  }

  var SVGNS = 'http://www.w3.org/2000/svg';
  var ICONS = {
    mic: 'M12 15a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v6a3 3 0 0 0 3 3Zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.92V21h2v-2.08A7 7 0 0 0 19 12h-2Z',
    vid: 'M15 8a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2v-2.5l4.3 3.1A1 1 0 0 0 21 15.8V8.2a1 1 0 0 0-1.7-.8L15 10.5V8Z',
    up: 'M12 4 5 11l1.4 1.4L11 7.8V20h2V7.8l4.6 4.6L19 11z',
    end: 'M12 9c-1.6 0-3.15.25-4.6.72v3.1c0 .39-.23.74-.56.9-.98.49-1.87 1.12-2.66 1.85-.18.18-.43.28-.7.28-.28 0-.53-.11-.71-.29L.29 13.08a.956.956 0 0 1-.29-.7c0-.28.11-.53.29-.71C3.34 8.78 7.46 7 12 7s8.66 1.78 11.71 4.67c.18.18.29.43.29.71 0 .28-.11.53-.29.71l-2.48 2.48c-.18.18-.43.29-.71.29-.27 0-.52-.11-.7-.28a11.27 11.27 0 0 0-2.67-1.85.996.996 0 0 1-.56-.9v-3.1C15.15 9.25 13.6 9 12 9z',
    x: 'M6.4 5 5 6.4 10.6 12 5 17.6 6.4 19 12 13.4 17.6 19 19 17.6 13.4 12 19 6.4 17.6 5 12 10.6z'
  };

  function icon(name) {
    var svg = document.createElementNS(SVGNS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    var path = document.createElementNS(SVGNS, 'path');
    path.setAttribute('d', ICONS[name]);
    path.setAttribute('fill', 'currentColor');
    svg.appendChild(path);
    return svg;
  }

  function avatar(small) {
    var a = el('span', 'hp-av' + (small ? ' hp-av-sm' : ''), '?');
    a.setAttribute('aria-hidden', 'true');
    return a;
  }

  // mount(rootEl, {step, chips, onVoice, onVideo}) ->
  //   {open, close, setStep(step, chips), setCallState(state, mode), callArea}
  var SIZE_KEY = 'hp-size', STEP_PX = 16, MIN_W = 300, MIN_H = 360, BOTTOM_STACK_PX = 156;

  function mount(rootEl, opts) {
    opts = opts || {};
    var step = opts.step || null;
    var chips = (opts.chips || []).slice(0, 3);
    var busy = false, limited = false, lastBubble = null, started = false, historyDone = false;
    var lastMessage = null, countdown = null, blocked = false, callState = 'idle', callMode = 'audio';
    var noticeShown = false; // the status line holds a call notice, not a chat status
    var peekText = opts.peek || null, peekTimer = null, peekHideTimer = null;
    var PEEK_DELAY_MS = typeof opts.peekDelayMs === 'number' ? opts.peekDelayMs : 4000;
    var PEEK_SHOW_MS = 9000;

    var launch = el('button', 'hp-launch');
    launch.type = 'button';
    launch.setAttribute('aria-expanded', 'false');
    launch.setAttribute('aria-label', 'Workshop help');
    launch.setAttribute('aria-controls', 'hp-card');
    launch.appendChild(avatar(true));
    launch.appendChild(el('span', 'hp-launch-text', 'Help'));
    // The nudge is a hint: once the card has been opened this session it never returns.
    function seen(set) {
      try {
        if (set) sessionStorage.setItem('hp-seen', '1');
        return sessionStorage.getItem('hp-seen') === '1';
      } catch (e) { return false; }
    }
    if (seen()) launch.classList.add('hp-seen');

    var card = el('section', 'hp-card');
    card.id = 'hp-card';
    card.hidden = true;
    card.setAttribute('aria-label', 'Workshop help');

    var grip = el('button', 'hp-grip');
    grip.type = 'button';
    grip.setAttribute('aria-label', 'Resize help card (arrow keys, or drag)');

    var head = el('header', 'hp-head');
    var who = el('div', 'hp-who');
    who.appendChild(el('h2', 'hp-title', 'Workshop help'));
    head.appendChild(who);
    var audioBtn = el('button', 'hp-ft');
    audioBtn.type = 'button';
    var videoBtn = el('button', 'hp-ft');
    videoBtn.type = 'button';
    var closeBtn = el('button', 'hp-close');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', 'Close');
    closeBtn.appendChild(icon('x'));
    head.appendChild(audioBtn);
    head.appendChild(videoBtn);
    head.appendChild(closeBtn);

    var callArea = el('div', 'hp-call-area');

    var transcript = el('div', 'hp-transcript');
    transcript.setAttribute('role', 'log');
    transcript.setAttribute('aria-live', 'polite');
    transcript.setAttribute('aria-label', 'Conversation');
    transcript.tabIndex = 0;

    var status = el('div', 'hp-status');
    status.hidden = true;

    var form = el('form', 'hp-composer');
    var input = el('input', 'hp-input');
    input.type = 'text';
    input.maxLength = 1000;
    input.autocomplete = 'off';
    input.placeholder = 'Ask a question';
    input.setAttribute('aria-label', 'Your question');
    var send = el('button', 'hp-send');
    send.type = 'submit';
    send.setAttribute('aria-label', 'Send');
    send.appendChild(icon('up'));
    form.appendChild(input);
    form.appendChild(send);

    [grip, head, callArea, transcript, status, form].forEach(function (n) { card.appendChild(n); });
    // ---- peek: once per version, a bubble beside the launcher asks one question about it ----
    var peek = el('div', 'hp-peek');
    peek.hidden = true;
    peek.setAttribute('role', 'status');
    var peekAsk = el('button', 'hp-peek-ask');
    peekAsk.type = 'button';
    peekAsk.appendChild(el('span', 'hp-peek-who', 'Workshop help'));
    var peekQ = el('span', 'hp-peek-q');
    peekAsk.appendChild(peekQ);
    var peekX = el('button', 'hp-peek-x', '\u00d7');
    peekX.type = 'button';
    peekX.setAttribute('aria-label', 'Dismiss');
    peek.appendChild(peekAsk);
    peek.appendChild(peekX);

    function peeked(s, set) {
      try {
        if (set) sessionStorage.setItem('hp-peeked:' + s, '1');
        return sessionStorage.getItem('hp-peeked:' + s) === '1';
      } catch (e) { return !!set; }
    }
    function hidePeek() { clearTimeout(peekHideTimer); peek.hidden = true; }
    function showPeek() {
      // Never over the open card, a live call, or the connect drawer; once per version.
      if (!peekText || !step || peeked(step) || !card.hidden || callState !== 'idle'
          || blocked || launch.classList.contains('hp-away')) return;
      peekQ.textContent = peekText;
      peek.hidden = false;
      peeked(step, true);
      peekHideTimer = setTimeout(hidePeek, PEEK_SHOW_MS);
    }
    function schedulePeek() {
      clearTimeout(peekTimer);
      hidePeek();
      if (peekText && step && !peeked(step)) peekTimer = setTimeout(showPeek, PEEK_DELAY_MS);
    }
    peekAsk.addEventListener('click', function () {
      var q = peekText;
      hidePeek();
      open();
      if (q) submit(q);
    });
    peekX.addEventListener('click', hidePeek);

    rootEl.appendChild(launch);
    rootEl.appendChild(peek);
    rootEl.appendChild(card);

    // ---- corner resize (desktop; the CSS vars only apply at 768px and wider) ----
    function sideDocked() { return window.matchMedia('(min-width: 1220px)').matches; }
    // The page zooms body to 0.8 on wide screens. Pointer and viewport numbers are screen px;
    // the card is sized in CSS px, so convert with the body zoom.
    function zoom() {
      try {
        var z = parseFloat(getComputedStyle(document.body).zoom);
        return z > 0 ? z : 1;
      } catch (e) { return 1; }
    }
    function viewW() { return window.innerWidth / zoom(); }
    function viewH() { return window.innerHeight / zoom(); }
    function limits() {
      // Below 1220px the card sits above the pill, which sits above the page's bottom-right stack.
      var bottom = sideDocked() ? 16 : BOTTOM_STACK_PX;
      return {
        maxW: Math.max(MIN_W, Math.min(720, viewW() - 140)),
        maxH: Math.max(MIN_H, viewH() - bottom - 16)
      };
    }
    function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi < lo ? lo : hi, v)); }
    var size = null;  // {w, h, b} in px once the user has resized
    function applySize() {
      if (!size) return;
      card.classList.add('hp-sized');
      card.style.setProperty('--hp-w', size.w + 'px');
      card.style.setProperty('--hp-h', size.h + 'px');
      card.style.setProperty('--hp-b', size.b + 'px');
    }
    function saveSize() {
      try { sessionStorage.setItem(SIZE_KEY, JSON.stringify(size)); } catch (e) { /* ignore */ }
    }
    try {
      var saved = JSON.parse(sessionStorage.getItem(SIZE_KEY) || 'null');
      if (saved && isFinite(saved.w) && isFinite(saved.h) && isFinite(saved.b)) size = saved;
    } catch (e) { /* ignore */ }
    function setSize(w, h) {
      var lim = limits();
      if (!size) {
        var r = card.getBoundingClientRect();
        var z = zoom();
        size = { w: r.width / z, h: r.height / z, b: Math.max(16, Math.round((window.innerHeight - r.bottom) / z)) };
      }
      // Docked: the bottom edge stays where it is and the card grows upward, never sliding.
      size.b = Math.max(16, Math.min(size.b, viewH() - MIN_H - 16));
      size.w = Math.round(clamp(w, MIN_W, lim.maxW));
      size.h = Math.round(clamp(h, MIN_H, sideDocked() ? Math.min(lim.maxH, viewH() - size.b - 16) : lim.maxH));
      applySize();
    }
    // A restored or older size is clamped to what fits now, on load and when the window changes.
    if (size) setSize(size.w, size.h);
    window.addEventListener('resize', function () { if (size) setSize(size.w, size.h); });
    (function () {
      var dragging = false, sx = 0, sy = 0, sw = 0, sh = 0;
      grip.addEventListener('pointerdown', function (e) {
        dragging = true; sx = e.clientX; sy = e.clientY;
        var r = card.getBoundingClientRect(); sw = r.width / zoom(); sh = r.height / zoom();
        setSize(sw, sh);
        try { grip.setPointerCapture(e.pointerId); } catch (x) { /* ignore */ }
        e.preventDefault();
      });
      grip.addEventListener('pointermove', function (e) {
        if (dragging) setSize(sw + (sx - e.clientX) / zoom(), sh + (sy - e.clientY) / zoom());
      });
      function end(e) {
        if (!dragging) return;
        dragging = false;
        try { grip.releasePointerCapture(e.pointerId); } catch (x) { /* ignore */ }
        saveSize();
      }
      grip.addEventListener('pointerup', end);
      grip.addEventListener('pointercancel', end);
      grip.addEventListener('keydown', function (e) {
        var dw = 0, dh = 0;
        if (e.key === 'ArrowLeft') dw = STEP_PX; else if (e.key === 'ArrowRight') dw = -STEP_PX;
        else if (e.key === 'ArrowUp') dh = STEP_PX; else if (e.key === 'ArrowDown') dh = -STEP_PX;
        else return;
        e.preventDefault();
        var r = card.getBoundingClientRect();
        setSize(r.width / zoom() + dw, r.height / zoom() + dh);
        saveSize();
      });
    })();

    // ---- call buttons: two labeled pills; the live one turns into a red "End" ----
    function setBtn(btn, kind, mode, state) {
      var live = state === 'live' && mode === kind;
      var otherBusy = state !== 'idle' && mode !== kind;
      btn.textContent = '';
      btn.className = 'hp-ft' + (live || (state === 'connecting' && mode === kind) ? ' hp-live' : '');
      var cancel = state === 'connecting' && mode === kind;
      btn.appendChild(icon(live || cancel ? 'end' : kind === 'audio' ? 'mic' : 'vid'));
      btn.appendChild(el('span', 'hp-ft-text', live ? 'End' : cancel ? 'Cancel' : kind === 'audio' ? 'Voice' : 'Video'));
      // hang-up stays available while connecting: Cancel calls the same handler
      btn.disabled = otherBusy;
      if (blocked && state === 'idle') btn.disabled = true; // the page's own call is live
      var noun = kind === 'audio' ? 'Voice' : 'Video';
      btn.setAttribute('aria-label', live ? 'End ' + (kind === 'audio' ? 'audio' : 'video') + ' call'
        : cancel ? 'Cancel ' + noun.toLowerCase() + ' call'
        : noun + ' call with workshop help');
    }
    function setCallState(state, mode) {
      state = state || 'idle';
      mode = mode || 'audio';
      callState = state; callMode = mode;
      setBtn(audioBtn, 'audio', mode, state);
      setBtn(videoBtn, 'video', mode, state);
      launch.classList.toggle('hp-calling', state !== 'idle');
      if (state !== 'idle') hidePeek();
    }
    audioBtn.addEventListener('click', function () { if (opts.onVoice) opts.onVoice(); });
    videoBtn.addEventListener('click', function () { if (opts.onVideo) opts.onVideo(); });
    setCallState('idle');

    function syncSend() {
      send.disabled = busy || limited || !input.value.trim();
      input.setAttribute('aria-busy', busy ? 'true' : 'false');
    }

    function scrollDown() { transcript.scrollTop = transcript.scrollHeight; }

    function bubble(role, text) {
      var b = el('div', 'hp-msg hp-' + (role === 'user' ? 'user' : 'bot'));
      renderText(b, text);
      transcript.appendChild(b);
      scrollDown();
      return b;
    }

    function setStatus(kind, text, action) {
      clearInterval(countdown);
      noticeShown = false;
      status.textContent = '';
      status.className = 'hp-status' + (kind ? ' hp-' + kind : '');
      status.hidden = !kind;
      if (!kind) return;
      status.setAttribute('role', kind === 'error' ? 'alert' : 'status');
      status.appendChild(el('span', null, text));
      if (action) {
        var btn = el('button', 'hp-retry', action.label);
        btn.type = 'button';
        btn.addEventListener('click', action.fn);
        status.appendChild(btn);
      }
    }

    // ---- suggestions live in the conversation ----
    function suggestRow(list, cls) {
      var row = el('div', 'hp-suggest ' + cls);
      row.setAttribute('role', 'group');
      row.setAttribute('aria-label', 'Suggested questions');
      list.slice(0, 3).forEach(function (q) {
        var c = el('button', 'hp-chip', q);
        c.type = 'button';
        c.addEventListener('click', function () { submit(q); });
        row.appendChild(c);
      });
      return row;
    }
    function clearSuggestions() {
      Array.prototype.forEach.call(transcript.querySelectorAll('.hp-suggest, .hp-welcome'), function (n) { n.remove(); });
    }
    // Empty transcript: a welcome line with this step's starter questions.
    function renderWelcome() {
      var old = transcript.querySelector('.hp-welcome');
      if (old) old.remove();
      if (started || !historyDone || transcript.querySelector('.hp-msg')) return;
      var w = el('div', 'hp-welcome');
      w.appendChild(el('p', 'hp-welcome-text', 'Ask anything about this version or SignalWire.'));
      if (chips.length) w.appendChild(suggestRow(chips, 'hp-starters'));
      transcript.insertBefore(w, transcript.firstChild);
    }

    function thinking(on, label) {
      var t = transcript.querySelector('.hp-thinking');
      if (on && !t) {
        t = el('div', 'hp-msg hp-bot hp-thinking', label || 'Thinking');
        t.setAttribute('aria-label', 'Thinking');
        transcript.appendChild(t);
        scrollDown();
      } else if (!on && t) {
        t.remove();
      }
    }

    function startCountdown(seconds) {
      var left = Math.max(1, Math.round(seconds));
      limited = true;
      function msg() { return 'Too many questions right now. Try again in ' + left + 's.'; }
      setStatus('limited', msg());
      countdown = setInterval(function () {
        left -= 1;
        if (left <= 0) { limited = false; setStatus(null); syncSend(); return; }
        status.firstChild.textContent = msg();
      }, 1000);
    }

    function submit(text, isRetry) {
      text = (text || '').trim();
      if (!text || busy || limited) return;
      busy = true;
      lastMessage = text;
      var first = !started;
      started = true;
      setStatus(null);
      clearSuggestions();
      if (!isRetry) lastBubble = bubble('user', text);
      input.value = '';
      thinking(true, first ? 'Starting the conversation' : 'Thinking');
      syncSend();
      fetch('/api/help/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text, step: step })
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (data) {
          return { r: r, data: data };
        });
      }).then(function (res) {
        thinking(false);
        var r = res.r, data = res.data;
        function retry() { submit(lastMessage, true); }
        if (r.ok) {
          bubble('assistant', String(data.reply || ''));
          var next = Array.isArray(data.suggestions) ? data.suggestions.filter(function (q) {
            return typeof q === 'string' && q;
          }) : [];
          if (next.length) {
            transcript.appendChild(suggestRow(next, 'hp-next'));
            scrollDown();
          }
          if (data.handoff_saved) {
            setStatus('handoff', 'Thanks, your question was passed to the SignalWire team. They will follow up.');
          }
        } else if (r.status === 429) {
          // Not sent: drop its bubble and put the text back so it is not duplicated on resend.
          if (lastBubble) { lastBubble.remove(); lastBubble = null; }
          if (first) { started = false; renderWelcome(); }
          input.value = text;
          startCountdown(parseInt(r.headers.get('Retry-After'), 10) || data.retry_after || 60);
        } else if (r.status === 413) {
          setStatus('error', 'That message is too long. Shorten it and send again.');
        } else if (r.status === 409) {
          setStatus('error', 'Still answering your last message. Try again in a moment.',
            { label: 'Retry', fn: retry });
        } else {
          setStatus('error', r.status === 503 ? 'Chat is not available right now.'
            : 'Something went wrong. Your message was not answered.', { label: 'Retry', fn: retry });
        }
      }).catch(function () {
        thinking(false);
        setStatus('error', 'Could not reach the server.',
          { label: 'Retry', fn: function () { submit(lastMessage, true); } });
      }).then(function () {
        busy = false;
        syncSend();
        if (!card.hidden && document.activeElement === document.body) input.focus();
      });
    }

    function open() {
      if (!card.hidden) return;
      card.hidden = false;
      launch.setAttribute('aria-expanded', 'true');
      launch.classList.add('hp-seen');
      seen(true);
      clearTimeout(peekTimer);
      hidePeek();
      document.body.classList.add('help-open');
      input.focus();
    }

    function close() {
      if (card.hidden) return;
      card.hidden = true;
      launch.setAttribute('aria-expanded', 'false');
      document.body.classList.remove('help-open');
      launch.focus();
    }

    launch.addEventListener('click', function () { card.hidden ? open() : close(); });
    closeBtn.addEventListener('click', close);
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !card.hidden && !e.defaultPrevented) close();
    });
    form.addEventListener('submit', function (e) { e.preventDefault(); submit(input.value); });
    input.addEventListener('input', syncSend);

    syncSend();
    schedulePeek();

    // The connect drawer is a full-height panel on the right edge (z 91): the launcher and
    // card would sit on top of it, so they step aside while it is open (hidden attribute).
    var drawer = document.getElementById('connect-drawer');
    function syncDrawer() {
      var away = !!(drawer && !drawer.hidden);
      launch.classList.toggle('hp-away', away);
      card.classList.toggle('hp-away', away);
      if (away) hidePeek();
    }
    if (drawer && window.MutationObserver) {
      new MutationObserver(syncDrawer).observe(drawer, { attributes: true, attributeFilter: ['hidden'] });
    }
    syncDrawer();

    // Continuity across page navigation. Reads history only; never creates a conversation.
    fetch('/api/help/history').then(function (r) {
      return r.ok ? r.json() : [];
    }).then(function (msgs) {
      if (Array.isArray(msgs) && msgs.length && !started) {
        msgs.forEach(function (m) { bubble(m && m.role, String((m && m.content) || '')); });
        started = true;
      }
    }).catch(function () { /* restoring is best effort */ }).then(function () {
      historyDone = true;
      renderWelcome();
    });

    return {
      open: open,
      close: close,
      callArea: callArea,
      setCallState: setCallState,
      // The page's own voice call is live: Voice and Video stay off until it ends.
      setBlocked: function (b) {
        b = !!b;
        if (b !== blocked) { blocked = b; setCallState(callState, callMode); }
        if (b) hidePeek();
      },
      // A call problem to show in the card (plain text).
      // Never touches a chat status: the rate-limit countdown, retry and hand-off lines stay.
      notice: function (text) {
        if (limited) return;
        if (text) { setStatus('error', text); noticeShown = true; }
        else if (noticeShown) setStatus(null);
      },
      setStep: function (s, newChips, newPeek) {
        var changed = (s || null) !== step;
        step = s || null;
        if (newPeek !== undefined) peekText = newPeek || null;
        if (changed) schedulePeek();
        if (Array.isArray(newChips)) {
          chips = newChips.slice(0, 3);
          renderWelcome();
        }
      }
    };
  }

  window.HelpPanel = { mount: mount };
})();
