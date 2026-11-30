/* Live Wire — real-time feed of browser/AI/SWAIG events for the browser-call
   section. window.renderLiveWire(el) mounts it; window.LiveWire.injectLocal(
   type, summary) adds browser-side (widget) events locally. */
(function (global) {
  "use strict";
  var listEl = null, seen = {}, count = 0, MAX_ROWS = 200;
  var es = null;
  var SOURCES = {
    browser: { icon: "🌐", cls: "lw-browser", label: "Browser" },
    ai: { icon: "🤖", cls: "lw-ai", label: "AI kernel" },
    swaig: { icon: "⚡", cls: "lw-swaig", label: "Server tool" }
  };
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function fmtTime(ts) {
    var d = ts ? new Date(ts * 1000) : new Date();
    return d.toLocaleTimeString([], { hour12: false }) ;
  }
  function row(source, type, summary, ts) {
    if (!listEl) return;
    var s = SOURCES[source] || SOURCES.swaig;
    var empty = listEl.querySelector(".lw-empty");
    if (empty) empty.remove();
    var div = document.createElement("div");
    div.className = "lw-row " + s.cls;
    div.innerHTML = '<span class="lw-time">' + esc(fmtTime(ts)) + "</span>" +
      '<span class="lw-src">' + s.icon + " " + esc(s.label) + "</span>" +
      '<span class="lw-msg">' + esc(summary || type) + "</span>";
    listEl.appendChild(div);
    count++;
    while (count > MAX_ROWS && listEl.firstChild) {
      listEl.removeChild(listEl.firstChild);
      count--;
    }
    listEl.scrollTop = listEl.scrollHeight;
  }
  /* Page-wide fanout: the bottom-right Event Log (and anything else)
     subscribes to the same session-scoped stream the finale panel shows. */
  var subs = [];
  function fanout(e) {
    subs.forEach(function (fn) { try { fn(e); } catch (err) { /* one bad subscriber must not break the feed */ } });
  }
  function dispatch(e) {
    if (!e || seen[e.seq]) return;
    seen[e.seq] = 1;
    row(e.source, e.type, e.summary, e.ts);
    fanout(e);
  }
  function handleBatch(ev) {
    var evs = [];
    try { evs = JSON.parse(ev.data) || []; } catch (e) { return; }
    evs.forEach(dispatch);
  }
  /* Polling fallback: some proxies (trycloudflare quick tunnels, verified
     live) return the SSE headers but buffer the body forever. The server
     sends an immediate "hello" frame; if it hasn't arrived shortly after
     the stream opens, the stream is dead — close it and poll instead. */
  var HELLO_TIMEOUT_MS = 4000, POLL_INTERVAL_MS = 1500;
  var helloTimer = null, pollTimer = null, pollCursor = 0, polling = false;
  function pollTick() {
    fetch("/api/live-events/poll?since=" + pollCursor)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (body) {
        if (!body) return;
        pollCursor = body.cursor || pollCursor;
        (body.events || []).forEach(dispatch);
      })
      .catch(function () { /* transient; next tick retries */ });
  }
  function startPolling() {
    if (polling) return;
    polling = true;
    if (es) { es.close(); es = null; }
    pollTick();
    if (!global.document || !global.document.hidden) {
      pollTimer = setInterval(pollTick, POLL_INTERVAL_MS);
    }
  }
  // Pause the poll interval while the tab is hidden (no point burning
  // requests on a backgrounded tab) and resume — with an immediate catch-up
  // tick — when it becomes visible again.
  if (global.document) {
    global.document.addEventListener("visibilitychange", function () {
      if (!polling) return;
      if (global.document.hidden) {
        if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      } else if (!pollTimer) {
        pollTick();
        pollTimer = setInterval(pollTick, POLL_INTERVAL_MS);
      }
    });
  }
  // No ghost polling: stop the interval outright when the page is torn down.
  global.addEventListener("pagehide", function () {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  });
  // pagehide can fire without a matching visibilitychange (e.g. bfcache
  // navigation away and back) — that leaves `polling` true with no timer and
  // no recovery door, since visibilitychange only resumes an already-paused
  // poll. pageshow (including bfcache restores) is the reliable counterpart:
  // catch up immediately and restart the interval if polling should still be
  // running but isn't.
  global.addEventListener("pageshow", function () {
    if (polling && !pollTimer && !(global.document && global.document.hidden)) {
      pollTick();
      pollTimer = setInterval(pollTick, POLL_INTERVAL_MS);
    }
  });
  function connect() {
    if (es || polling || !global.EventSource) return;
    es = new EventSource("/api/live-events");
    es.addEventListener("live", handleBatch);
    es.addEventListener("hello", function () {
      clearTimeout(helloTimer);
      helloTimer = null;
    });
    clearTimeout(helloTimer);
    helloTimer = setTimeout(startPolling, HELLO_TIMEOUT_MS);
  }
  global.LiveWire = {
    injectLocal: function (type, summary) { row("browser", type, summary); },
    connect: connect,
    subscribe: function (fn) { subs.push(fn); connect(); }
  };
  global.renderLiveWire = function (el) {
    if (!el) return;
    /* Reconnect so the server replays the recent per-session tail into the
       freshly-built list. Subscribers dedupe by seq, so the replay is safe.
       In polling mode, rewinding the cursor achieves the same replay. */
    if (es) { es.close(); es = null; }
    if (polling) pollCursor = 0;
    seen = {};
    count = 0;
    el.innerHTML = '<div class="lw-head">LIVE WIRE <span class="lw-sub">one call · three views</span></div>' +
      '<div class="lw-list"><p class="muted lw-empty">Place a call — this panel lights up with everything the SDK sees.</p></div>';
    listEl = el.querySelector(".lw-list");
    if (!global.EventSource) {
      startPolling();
      return;
    }
    connect();
  };
})(window);
