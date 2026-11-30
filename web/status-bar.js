/* Shared status strip + credentials chip, on every showcase surface.
   - Chip states: connected (visitor's own space) / workshop credentials
     (house .env creds power all inbound demos) / not connected.
   - Clicking the chip opens the page's own connect UI (the workshop's
     drawer via window.openConnectDrawer, the shell's dialog via
     #connect-open) — that UI already handles log in AND disconnect, so the
     chip stays a single glanceable control instead of a second menu.
   - On pages without their own #api-ticker (the shell), this also renders
     the thin "SignalWire REST" strip and instruments fetch('/api/...') so
     REST activity reads the same everywhere. The workshop keeps its own
     apiBus-driven ticker and gets only the chip. */
(function () {
  function el(html) {
    var t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  }

  function openConnectUI() {
    if (window.openConnectDrawer) { window.openConnectDrawer(); return; }
    var btn = document.getElementById("connect-open");
    if (btn) btn.click();
  }

  function chipState(space, anon) {
    if (space && space.connected === true) {
      return { cls: "is-connected", label: (space.space || "connected"), title: "Connected to your space — click to manage" };
    }
    if (anon) {
      return { cls: "is-house", label: "workshop credentials", title: "Inbound demos run on the workshop's own space — log in to use yours" };
    }
    return { cls: "", label: "connect your space", title: "Log in with SignalWire" };
  }

  async function refreshChip(chip) {
    var space = null, anon = false;
    try { space = await fetch("/api/space").then(function (r) { return r.json(); }); } catch (e) { /* stay null */ }
    try {
      var n = await fetch("/api/workshop/numbers").then(function (r) { return r.json(); });
      anon = !!(n && n.anonymous_calling);
    } catch (e) { /* stay false */ }
    var s = chipState(space, anon);
    chip.className = "sw-credchip " + s.cls;
    chip.title = s.title;
    chip.querySelector(".cc-label").textContent = s.label;
  }

  function mountChip(parent) {
    var chip = el('<button type="button" class="sw-credchip" aria-haspopup="dialog">' +
      '<span class="cc-dot" aria-hidden="true"></span><span class="cc-label">…</span></button>');
    chip.addEventListener("click", openConnectUI);
    parent.appendChild(chip);
    refreshChip(chip);
    // The connect flows don't broadcast an event; refresh when the tab
    // regains focus and on a slow poll so the chip converges after login.
    window.addEventListener("focus", function () { refreshChip(chip); });
    setInterval(function () { refreshChip(chip); }, 30000);
    return chip;
  }

  function instrumentFetchInto(bar) {
    var textEl = bar.querySelector(".sw-statusbar-text");
    var orig = window.fetch;
    window.fetch = function (input, init) {
      var url = typeof input === "string" ? input : (input && input.url) || "";
      var method = ((init && init.method) || (input && input.method) || "GET").toUpperCase();
      var isApi = url.indexOf("/api/") === 0 || url.indexOf(location.origin + "/api/") === 0;
      var t0 = isApi ? performance.now() : 0;
      if (isApi) bar.classList.add("is-active");
      var p = orig.apply(this, arguments);
      if (!isApi) return p;
      return p.then(function (resp) {
        var ms = Math.round(performance.now() - t0);
        var okCls = resp.ok ? "sw-statusbar-ok" : "sw-statusbar-err";
        textEl.innerHTML = method + " " + url.replace(location.origin, "") +
          ' <span class="' + okCls + '">' + resp.status + "</span>" +
          '<span class="sw-statusbar-ms">' + ms + "ms</span>";
        bar.classList.remove("is-active");
        return resp;
      }, function (err) {
        bar.classList.remove("is-active");
        textEl.innerHTML = method + " " + url.replace(location.origin, "") +
          ' <span class="sw-statusbar-err">network error</span>';
        throw err;
      });
    };
  }

  function boot() {
    var ownTicker = document.getElementById("api-ticker");
    if (ownTicker) {           // workshop: existing strip, add only the chip
      mountChip(ownTicker);
      return;
    }
    var bar = el('<div class="sw-statusbar" aria-live="polite">' +
      '<span class="sw-statusbar-eyebrow">SignalWire REST</span>' +
      '<span class="sw-statusbar-dot" aria-hidden="true"></span>' +
      '<span class="sw-statusbar-text">idle, waiting for activity</span></div>');
    document.body.prepend(bar);
    mountChip(bar);
    instrumentFetchInto(bar);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
