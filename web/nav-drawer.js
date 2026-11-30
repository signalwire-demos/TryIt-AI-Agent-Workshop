/* Shared left nav drawer — the one menu on every showcase surface.
   Usage: ShowcaseNav.init({ burgerMount: "header.top" })
   - Binds an existing #nav-burger, or injects one at burgerMount.
   - Skips entirely when the page runs inside the shell's iframe (the shell
     already owns a drawer; two would stack).
   - The demo list comes from /api/nav (one source of truth for all pages);
     it lists the demo experiences only — never workshop-internal steps.
   - Absorbs the retired right-side overlay's behaviors: the
     window.showcaseOverlay {open, close} API, the open-once-when-the-
     workshop-finishes flow, and live "in your space" badge refresh.
   - Pages with page-specific rows (the workshop's account chip and Start
     over) append them to the returned drawer's .nav-drawer-foot. */
(function () {
  var LINKS = [
    { label: "Docs ↗", href: "https://signalwire.com/docs/server-sdks/reference/python" },
    { label: "GitHub ↗", href: "https://github.com/orgs/signalwire-demos" },
    { label: "SignalWire AI ↗", href: "https://ai.signalwire.com/" },
  ];
  var LOGO = "https://mcdn.signalwire.com/images/v2/loud/LogoLarge.png";

  function el(html) {
    var t = document.createElement("template");
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function itemHtml(item) {
    var badge = item.claimed ? '<span class="nav-badge" data-badge>in your space</span>' : "";
    var body = '<span class="nav-thumb">' + esc(item.thumb) + "</span><span>" + esc(item.title) + "</span>" + badge;
    if (item.disabled) {
      return '<span class="nav-drawer-demo is-disabled" data-key="' + esc(item.key) + '">' + body +
        '<small>' + esc(item.note || "") + "</small></span>";
    }
    var here = location.pathname + location.hash;
    // `exact`: match only this exact path+hash, never a prefix. Currently
    // unused -- it existed for the retired "SignalWire Showcase" row, which
    // pointed at /experiences while every demo row deep-links to
    // /experiences#/<key>, so a prefix match marked Showcase current on every
    // demo page too. Kept for whichever row next needs a bare-root link.
    var active = item.exact ? here === item.href
      : item.href === "/" ? location.pathname === "/"
      : here.indexOf(item.href) === 0
        // A hosted app page is that demo's surface even though the menu
        // links to its gallery view.
        || (item.key && location.pathname.indexOf("/apps/" + item.key + "/") === 0);
    return '<a class="nav-drawer-demo' + (active ? " active" : "") + '" data-key="' + esc(item.key) + '" href="' + esc(item.href) + '"' +
      (item.external ? ' target="_blank" rel="noopener"' : "") +
      (active ? ' aria-current="page"' : "") + ">" + body + "</a>";
  }

  function init(opts) {
    opts = opts || {};
    if (window.top !== window.self) return null; // hosted inside the shell iframe

    var burger = document.getElementById("nav-burger");
    if (!burger) {
      burger = el('<button id="nav-burger" class="nav-burger" aria-label="Open showcase menu"' +
        ' aria-expanded="false" aria-controls="nav-drawer"><span></span><span></span><span></span></button>');
      var mount = opts.burgerMount ? document.querySelector(opts.burgerMount) : document.body;
      (mount || document.body).prepend(burger);
    }

    var links = LINKS.map(function (l) {
      return '<a href="' + l.href + '" target="_blank" rel="noopener">' + l.label + "</a>";
    }).join("");

    var scrim = el('<div id="nav-scrim" class="nav-scrim" hidden></div>');
    var drawer = el('<aside id="nav-drawer" class="nav-drawer" hidden aria-label="Showcase menu">' +
      '<div class="nav-drawer-head">' +
      '<button id="nav-drawer-close" class="nav-drawer-close" aria-label="Close menu">×</button>' +
      '<img src="' + LOGO + '" alt=""><span>SignalWire Showcase</span></div>' +
      '<div class="nav-drawer-scroll">' +
      // The first section is where a visitor learns to build: the workshop,
      // the Post-Prompt Viewer and the SignalWire Recipes link-out. /api/nav
      // sends it as its first group (experiences/registry.py LEARN_GROUP) and
      // replaces this placeholder, which only keeps the workshop and recipes
      // reachable if that fetch fails. The "SignalWire Showcase" row that
      // pointed at /experiences is deliberately gone -- the page still serves,
      // because every demo row deep-links into it as /experiences#/<key>.
      '<div id="nav-drawer-demos">' +
      '<div class="nav-drawer-group"><div class="nav-drawer-eyebrow">Learn the SDK</div>' +
      itemHtml({ key: "workshop", title: "SignalWire SDK Workshop", thumb: "🎓", href: "/" }) +
      itemHtml({ key: "recipes", title: "SignalWire Recipes", thumb: "📚",
                 href: "https://signalwire.com/developers/demos/", external: true }) +
      "</div></div>" +
      '<div class="nav-drawer-group nav-drawer-links">' + links + "</div>" +
      "</div>" +
      '<div class="nav-drawer-foot"></div></aside>');
    document.body.appendChild(scrim);
    document.body.appendChild(drawer);

    fetch("/api/nav")
      .then(function (r) { return r.json(); })
      .then(function (data) {
        var demos = document.getElementById("nav-drawer-demos");
        if (!demos || !data || !data.groups) return;
        demos.innerHTML = data.groups.map(function (grp) {
          return '<div class="nav-drawer-group"><div class="nav-drawer-eyebrow">' + esc(grp.group) + "</div>" +
            grp.items.map(itemHtml).join("") + "</div>";
        }).join("");
      })
      .catch(function () { /* menu still shows workshop + links */ });

    function setOpen(open) {
      drawer.hidden = !open;
      scrim.hidden = !open;
      burger.setAttribute("aria-expanded", String(open));
      if (open) document.getElementById("nav-drawer-close").focus();
    }
    burger.addEventListener("click", function () { setOpen(drawer.hidden); });
    scrim.addEventListener("click", function () { setOpen(false); });
    drawer.querySelector("#nav-drawer-close").addEventListener("click", function () { setOpen(false); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !drawer.hidden) setOpen(false);
    });

    // Compat with the retired right-side overlay's API.
    var api = { open: function () { setOpen(true); }, close: function () { setOpen(false); } };
    window.showcaseOverlay = api;

    // Account block in the foot: the connected space when logged in, a
    // log-in / sign-up push when not. The workshop page moves its own
    // richer account chip into this foot (bootNavDrawer), so skip there.
    if (!document.getElementById("acct-chip")) {
      var foot = drawer.querySelector(".nav-drawer-foot");
      var acct = el('<div class="nav-acct"></div>');
      foot.appendChild(acct);
      var renderAcct = function () {
        fetch("/api/space").then(function (r) { return r.json(); }).then(function (sp) {
          if (sp && sp.connected === true) {
            acct.innerHTML =
              '<div class="nav-acct-row is-connected"><span class="nav-acct-dot"></span>' +
              '<span class="nav-acct-space">' + esc(sp.space || "connected") + "</span>" +
              '<button type="button" class="nav-acct-manage">Manage</button></div>';
          } else {
            acct.innerHTML =
              '<div class="nav-acct-row"><span class="nav-acct-dot"></span><span>Not logged in</span></div>' +
              '<button type="button" class="nav-acct-login">Log in with SignalWire</button>' +
              '<a class="nav-acct-signup" href="https://signalwire.com/signup" target="_blank" rel="noopener">New here? Create a free Space ↗</a>';
          }
        }).catch(function () { /* leave empty */ });
      };
      acct.addEventListener("click", function (e) {
        if (!e.target.closest(".nav-acct-login, .nav-acct-manage")) return;
        setOpen(false);
        if (window.openConnectDrawer) { window.openConnectDrawer(); return; }
        var btn = document.getElementById("connect-open");
        if (btn) btn.click();
      });
      renderAcct();
      burger.addEventListener("click", renderAcct);
    }

    function applyClaimedBadges(claimed) {
      var set = {};
      (claimed || []).forEach(function (k) { set[k] = true; });
      drawer.querySelectorAll(".nav-drawer-demo[data-key]").forEach(function (item) {
        var key = item.getAttribute("data-key");
        var existing = item.querySelector("[data-badge]");
        if (set[key] && !existing) {
          item.appendChild(el('<span class="nav-badge" data-badge>in your space</span>'));
        } else if (!set[key] && existing) {
          existing.remove();
        }
      });
    }

    // Workshop SPA only: when the visitor finishes the workshop, open the
    // menu ONCE so the rest of the showcase introduces itself (same contract
    // the overlay had, localStorage-tracked so reloads never re-trigger).
    if (document.body.dataset.page === "workshop") {
      var STORAGE_KEY = "sw_overlay_shown:" + (window.SHOWCASE_SESSION_ID || "");
      var pollTimer = null;
      var forceOpenOnce = function () {
        if (localStorage.getItem(STORAGE_KEY)) return;
        localStorage.setItem(STORAGE_KEY, "1");
        setOpen(true);
      };
      var stopPolling = function () {
        if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
      };
      var pollTick = function () {
        fetch("/api/workshop/status")
          .then(function (r) { return r.json(); })
          .then(function (status) {
            applyClaimedBadges(status && status.claimed);
            if (status && status.workshop_done) { stopPolling(); forceOpenOnce(); }
          })
          .catch(function () { /* transient network hiccup: next tick retries */ });
      };
      pollTick();
      pollTimer = setInterval(pollTick, 5000);
      document.addEventListener("sw-call-ended", function () { stopPolling(); forceOpenOnce(); });
    }

    return { drawer: drawer, foot: drawer.querySelector(".nav-drawer-foot"), open: api.open, close: api.close };
  }

  window.ShowcaseNav = { init: init };
})();
