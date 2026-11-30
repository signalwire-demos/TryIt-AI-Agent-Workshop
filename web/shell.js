// App-shell view controller: wires overview data-goto buttons to tear down
// the active demo (hanging up any live/in-flight call), fetch the target
// partial, mount it, init its demo module, and update the URL hash. The
// shared nav drawer (nav-drawer.js) is the only menu; its links are plain
// anchors to /experiences#/<key>, so the browser's own hash navigation
// (caught by the hashchange listener below) is what selects the demo.
// Teardown-before-mount is the call-hygiene guarantee: no call outlives a switch.
(function () {
  const mount = document.getElementById('demo-mount');
  let active = { key: '__overview__', controller: null };

  // Publish the chrome's REAL height so .app-frame can size a hosted demo to
  // exactly the space left over. It used to subtract a hard-coded 105px, which
  // is a guess about the status strip + topbar: when it under-measures, the
  // page grows past the viewport, the sticky topbar scrolls up over the iframe,
  // and the top of the demo is clipped behind the header. Measuring removes
  // the guess, so any change to the burger, padding, wrapping nav, or the
  // user's font size stays correct.
  function syncChromeHeight() {
    const strip = document.querySelector('.sw-statusbar');
    const top = document.querySelector('.topbar');
    const h = (strip ? strip.getBoundingClientRect().height : 0)
            + (top ? top.getBoundingClientRect().height : 0);
    if (h > 0) {
      document.documentElement.style.setProperty('--shell-chrome', Math.ceil(h) + 'px');
    }
  }
  // The status strip is injected by status-bar.js (deferred), so it is often
  // absent on this first pass; observeChrome() is re-run after load to pick it
  // up. Re-observing an already-observed element is harmless.
  const chromeRO = window.ResizeObserver ? new ResizeObserver(syncChromeHeight) : null;
  function observeChrome() {
    syncChromeHeight();
    if (!chromeRO) return;
    ['.sw-statusbar', '.topbar'].forEach((sel) => {
      const node = document.querySelector(sel);
      if (node) chromeRO.observe(node);
    });
  }
  observeChrome();
  // Fonts land after first paint and change the topbar's height; the status
  // strip also grows when its credentials chip populates.
  window.addEventListener('load', observeChrome);
  window.addEventListener('resize', syncChromeHeight);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(observeChrome);

  // Tools drawer: the Event Log FAB is always on (Task 8) so it follows the
  // user across every view -- native demos, hosted apps, external frames,
  // and the overview. window.__drawerConsole is a SEPARATE ToolConsole
  // instance permanently bound to the drawer's own #console-feed-drawer; it
  // is never rebound on mount, unlike window.__toolConsole (which tracks
  // whichever native partial's in-page #console-feed is currently mounted,
  // for the sticky governance console). Hosted apps forward SignalWire
  // user_event frames via postMessage into __drawerConsole; native demos
  // feed it too, via showcase-call.js's handleUserEvent forward.
  const drawer = document.getElementById('tools-drawer');
  const drawerToggle = document.getElementById('tools-drawer-toggle');
  const drawerFeed = document.getElementById('console-feed-drawer');
  function setDrawerAvailable(on) {
    if (drawerToggle) drawerToggle.hidden = !on;
    if (!on) {
      if (drawer) { drawer.hidden = true; drawerClearSize(); }
      if (drawerToggle) drawerToggle.setAttribute('aria-expanded','false');
    }
  }
  setDrawerAvailable(true);   // the FAB is global from first paint, including the server-rendered overview
  // The drawer runs the dock, not the card: it has room for the code and the
  // card's three columns shredded it. The in-page rail keeps ToolConsole.
  if (window.ToolDock) window.__drawerConsole = new window.ToolDock(drawerFeed);
  else if (window.ToolConsole) window.__drawerConsole = new window.ToolConsole(drawerFeed);
  // Resizable via the top-left grip (corner-resize.js), size persisted
  // separately from the workshop Event Log's own key so the two popups don't
  // fight over one slot.
  const DRAWER_SIZE_KEY = 'swx.toolsdrawer.size';
  function drawerApplyStoredSize() {
    try {
      const raw = localStorage.getItem(DRAWER_SIZE_KEY);
      if (!raw) return;
      const { w, h } = JSON.parse(raw);
      if (w > 0) drawer.style.width = `${w}px`;
      if (h > 0) drawer.style.height = `${h}px`;
    } catch (_) { /* ignore malformed/blocked storage */ }
  }
  function drawerPersistSize() {
    try {
      localStorage.setItem(DRAWER_SIZE_KEY, JSON.stringify({
        w: drawer.offsetWidth, h: drawer.offsetHeight,
      }));
    } catch (_) { /* ignore quota/private-mode errors */ }
  }
  // The drawer stays docked by its CSS right/bottom corner and is resized
  // from the TOP-LEFT grip (corner-resize.js), which grows it toward the
  // cursor. Nothing re-anchors it, so there are no stored pixel coordinates
  // that could go stale across a window resize and land it off-screen.
  function drawerClearSize() {
    if (!drawer) return;
    drawer.style.width = ''; drawer.style.height = '';
  }
  let autoOpened = false;
  function setDrawerOpen(open) {
    if (!drawer) return;
    drawer.hidden = !open;
    if (drawerToggle) drawerToggle.setAttribute('aria-expanded', String(open));
    if (open) drawerApplyStoredSize();
    else drawerClearSize();
  }
  if (drawerToggle && drawer) drawerToggle.addEventListener('click', () => {
    setDrawerOpen(drawer.hidden);
  });
  if (drawer) {
    // Clicking anywhere outside shrinks the panel back to the FAB, so it is
    // dismissable without hunting for the toggle. pointerdown (not click) so
    // the panel is gone before the click lands on whatever is underneath.
    document.addEventListener('pointerdown', (e) => {
      if (drawer.hidden) return;
      if (drawer.contains(e.target)) return;
      if (drawerToggle && drawerToggle.contains(e.target)) return;
      setDrawerOpen(false);
    });
    // A click into a demo's iframe never reaches this document, so the
    // listener above cannot see it. Focus moving INTO an iframe is the signal
    // for that case -- and it is specific enough not to fire on a tab or app
    // switch, where activeElement stays whatever it already was.
    window.addEventListener('blur', () => {
      if (drawer.hidden) return;
      const el = document.activeElement;
      if (el && el.tagName === 'IFRAME') setDrawerOpen(false);
    });
  }
  if (drawer && window.CornerResize) {
    // Size is persisted only when the user finishes a grip drag, so a window
    // resize or zoom can never overwrite it with whatever the viewport
    // happens to be.
    window.CornerResize.attach(drawer, {
      label: 'Resize the event log',
      onEnd: drawerPersistSize,
    });
  }
  const drawerClear = document.getElementById('tools-drawer-clear');
  if (drawerClear) drawerClear.addEventListener('click', () => {
    const dock = window.__drawerConsole;
    if (dock && typeof dock.clear === 'function') { dock.clear(); return; }
    const feed = drawer && drawer.querySelector('#console-feed-drawer');
    if (feed) feed.innerHTML = '<p class="tools-drawer-empty">Start a call — tool calls appear here as they run.</p>';
  });
  window.addEventListener('message', (e) => {
    if (e.origin !== location.origin || !e.data) return;
    // A click inside a hosted demo's iframe never reaches this document, and
    // the drawer AUTO-opens over hosted demos -- so without this relay from
    // _bridge.js the one place it opens by itself is the one place clicking
    // "outside" it could not dismiss it.
    if (e.data.type === 'sw_click') { setDrawerOpen(false); return; }
    if (e.data.type !== 'sw_event') return;
    try { if (window.__drawerConsole) window.__drawerConsole.handleEvent(e.data.event); } catch (err) { console.error(err); }
    // Auto-open the drawer on the first event of a hosted-app mount only --
    // native demos already show their own sticky console front-and-center.
    if (!autoOpened && drawer && drawer.hidden &&
        (window.SHOWCASE_HOSTED_KEYS || []).includes(active.key)) {
      autoOpened = true;
      // Through setDrawerOpen so an auto-opened drawer also restores the
      // size the user last dragged it to.
      setDrawerOpen(true);
    }
  });

  async function show(key) {
    if (key === active.key) return;
    // 1) HYGIENE: tear down the current demo (hangs up any live/in-flight call)
    if (active.controller && active.controller.destroy) {
      try { active.controller.destroy(); } catch (e) { console.error(e); }
    }
    active = { key, controller: null };
    autoOpened = false;   // re-arm the hosted-app auto-open for the new mount

    // 1a) external-frame experiences (e.g. postpromptviewer) live on their
    // own domain entirely -- frameability was verified (no X-Frame-Options/
    // CSP) so they mount cross-origin, straight from the registry's
    // external_url. The tools drawer FAB stays available but the feed stays
    // empty: postMessage from a cross-origin app the shell doesn't control
    // can't be trusted to arrive.
    const extUrl = (window.SHOWCASE_EXTERNAL_FRAMES || {})[key];
    if (extUrl) {
      mount.innerHTML = '';
      const frame = document.createElement('iframe');
      frame.className = 'app-frame';
      frame.src = extUrl;
      frame.setAttribute('allow', 'autoplay');
      frame.setAttribute('title', key);
      mount.appendChild(frame);
      // No __toolConsole rebind needed here: __drawerConsole is the
      // permanent drawer binding and isn't touched by which demo is mounted.
      // (The FAB is already available -- setDrawerAvailable(true) ran at init.)
      active.controller = { destroy() { mount.innerHTML = ''; } };
      return;
    }

    // 1b) hosted apps (real UI served from /apps/<key>/) mount as an iframe
    // instead of fetching a partial; window.SHOWCASE_HOSTED_KEYS (rendered
    // server-side from registry hosted_ui) is the source of truth.
    const hosted = (window.SHOWCASE_HOSTED_KEYS || []).includes(key);
    if (hosted) {
      mount.innerHTML = '';
      const frame = document.createElement('iframe');
      frame.className = 'app-frame';
      // ?v= sidesteps HTTP caches that stored these documents back when the
      // SDK still stamped X-Frame-Options: DENY on them ("refused to connect").
      frame.src = '/apps/' + key + '/?v=' + (window.SHOWCASE_ASSET_V || '0');
      frame.setAttribute('allow', 'microphone; autoplay');
      frame.setAttribute('title', key);
      mount.appendChild(frame);
      // No __toolConsole rebind needed here: __drawerConsole is the
      // permanent drawer binding and isn't touched by which demo is mounted.
      active.controller = { destroy() { mount.innerHTML = ''; } };
      return;  // hosted apps do not use the partial/module path
    }

    // 2) fetch + mount the target partial
    let html;
    if (key === '__overview__') {
      const r = await fetch('/experiences');       // overview is embedded in shell; refetch fragment
      html = new DOMParser().parseFromString(await r.text(), 'text/html')
        .querySelector('[data-demo="__overview__"]').outerHTML;
    } else {
      const r = await fetch('/experiences/' + key + '/partial');
      if (!r.ok) { console.error('partial failed', r.status); return; }
      html = await r.text();
    }
    mount.innerHTML = html;
    mount.scrollTop = 0;

    // Point the dock at this experience's real tool source so a firing tool
    // can highlight the function that ran.
    if (window.__drawerConsole && window.__drawerConsole.setExperience) {
      window.__drawerConsole.setExperience(key);
    }

    // 2b) re-bind the Live Tools Console to the freshly-mounted partial's own
    // sticky #console-feed (distinct from the drawer's #console-feed-drawer,
    // so this never collides with the always-on FAB's bound instance).
    if (mount.querySelector('#console-feed') && window.ToolConsole) {
      window.__toolConsole = new window.ToolConsole();
    }

    // 3) init the demo module if it registered one (overview has none)
    const mod = (window.SHOWCASE_DEMOS || {})[key];
    if (mod && mod.init) {
      try { active.controller = mod.init(mount) || null; } catch (e) { console.error(e); }
    }
  }

  // Navigation goes through the hash so Back/Forward and deep links work:
  // clicks write location.hash, the hashchange listener mounts the view.
  function keyFromHash() {
    const k = location.hash.startsWith('#/') ? location.hash.slice(2) : '';
    if (!k) return '__overview__';
    const has = (obj, key) => Object.prototype.hasOwnProperty.call(obj || {}, key);
    return (has(window.SHOWCASE_DEMOS, k) ||
      (window.SHOWCASE_DEMO_KEYS || []).includes(k) ||
      has(window.SHOWCASE_EXTERNAL_FRAMES, k)) ? k : '__overview__';
  }
  function navigate(key) {
    const hash = key === '__overview__' ? '' : '#/' + key;
    if ((location.hash || '') === hash || (hash === '' && location.hash === '#')) {
      show(key);          // hash already there (or bare '#'): mount directly
      return;
    }
    if (hash === '') {
      // Clearing the hash: '' keeps a '#' in the bar; use pushState-free
      // native behavior and mount explicitly since hashchange still fires.
      location.hash = '';
    } else {
      location.hash = hash;
    }
  }
  window.addEventListener('hashchange', () => show(keyFromHash()));

  // overview teaser buttons + primary CTA (delegated, survives remounts)
  document.addEventListener('click', (e) => {
    const g = e.target.closest('[data-goto]');
    if (g) { e.preventDefault(); navigate(g.dataset.goto); }
  });
  // deep link on load: #/guacamole
  //
  // shell.html hid #demo-mount before first paint if the hash named a view, so
  // the server-rendered overview never flashes up ahead of the target. Reveal
  // it once the right view is mounted. This runs unconditionally: show() bails
  // early when a partial 404s, and an unknown key resolves to the overview
  // without calling show() at all, so anything less would leave the page blank.
  const revealMount = () => document.documentElement.classList.remove('deep-link-pending');
  const initial = keyFromHash();
  if (initial !== '__overview__') show(initial).finally(revealMount);
  else revealMount();

  window.__shell = { show, navigate };
})();
