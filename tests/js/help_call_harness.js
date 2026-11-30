// Runs web/help-call.js against a tiny fake DOM and prints one JSON result per scenario.
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[2], "utf8");

function makeDom() {
  const listeners = {};
  const doc = { activeElement: null };
  function fakeEl(tag) {
    const e = { tag, style: { setProperty(k, v) { this[k] = v; } }, children: [], hidden: false, attrs: {}, listeners: {}, isConnected: true,
      parentNode: null, id: "", tabIndex: 0, _text: "", disabled: false, _cls: new Set(),
      classList: {
        add: (c) => e._cls.add(c), remove: (c) => e._cls.delete(c), contains: (c) => e._cls.has(c),
        toggle: (c, on) => { if (on === undefined ? !e._cls.has(c) : on) e._cls.add(c); else e._cls.delete(c); } },
      set className(v) { e._cls = new Set(String(v).split(/\s+/).filter(Boolean)); },
      get className() { return [...e._cls].join(" "); },
      set textContent(v) { e._text = v; if (v === "") e.children = []; },
      get textContent() { return e._text; },
      setAttribute(k, v) { e.attrs[k] = v; }, getAttribute(k) { return e.attrs[k]; },
      appendChild(c) { e.children.push(c); c.parentNode = e; c.isConnected = true; return c; },
      remove() { if (e.parentNode) e.parentNode.children = e.parentNode.children.filter((x) => x !== e);
        e.parentNode = null; e.isConnected = false; },
      addEventListener(n, f) { e.listeners[n] = f; },
      focus() { doc.activeElement = e; }, play() { return Promise.resolve(); }, pause() {},
      getContext() { return new Proxy({}, { get: () => () => {}, set: () => true }); },
      click() { e.listeners.click && e.listeners.click(); },
      setSinkId(id) { e.sink = id; return Promise.resolve(); } };
    return e;
  }
  doc.body = fakeEl("body");
  doc.head = fakeEl("head");
  doc.createElement = fakeEl;
  doc.addEventListener = (n, f) => { (listeners[n] = listeners[n] || []).push(f); };
  doc.removeEventListener = (n, f) => { listeners[n] = (listeners[n] || []).filter((x) => x !== f); };
  doc.key = (key, extra = {}) => {
    const ev = Object.assign({ key, prevented: false, preventDefault() { this.prevented = true; } }, extra);
    (listeners.keydown || []).slice().forEach((f) => f(ev));
    return ev;
  };
  doc.listenerCount = () => (listeners.keydown || []).length;
  return { doc, fakeEl };
}

const find = (n, cls) => {
  if (n.classList && n.classList.contains(cls)) return n;
  for (const c of n.children) { const r = find(c, cls); if (r) return r; }
  return null;
};
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const okToken = async () => ({ ok: true, status: 200, json: async () => ({ token: "t", destination: "/public/x" }) });

async function scenario(name, { fetchImpl = okToken, scriptOutcomes = [true], dialImpl, kind = "HelpCall", after, extra = {}, noAwait = false, fakeTimers = false }) {
  const { doc, fakeEl } = makeDom();
  const events = [];
  const out = { name, events };
  const outcomes = [...scriptOutcomes];
  let dialCount = 0;
  let scripts = 0;
  const handlers = {};
  const win = { addEventListener(n, f) { handlers[n] = f; }, SHOWCASE_SESSION_ID: "sess-123" };
  // Fake timers record every setTimeout so a test can fire the 30 s connect timeout or the
  // 10-minute cap without waiting. Real timers (scaled 1/100) are used otherwise.
  const timers = [];
  const timeoutImpl = fakeTimers
    ? (f, ms) => { const t = { f, ms, live: true }; timers.push(t); return t; }
    : (f, ms) => setTimeout(f, Math.floor(ms / 100));
  const clearImpl = fakeTimers ? (t) => { if (t) t.live = false; } : clearTimeout;
  const fire = (ms) => { const t = timers.find((x) => x.live && x.ms === ms); if (t) { t.live = false; t.f(); } return !!t; };
  const mkAnalyser = () => ({ fftSize: 0, frequencyBinCount: 8, getByteFrequencyData() {} });
  const sandbox = {
    window: win, console, Promise, JSON, encodeURIComponent, Error, Uint8Array, Set,
    MediaStream: function (t) { this.t = t || []; this.getAudioTracks = () => this.t; },
    AudioContext: function () { this.createAnalyser = mkAnalyser; this.createMediaStreamSource = () => ({ connect() {} }); this.close = () => { out.ctxClosed = true; }; },
    matchMedia: () => ({ matches: false }), getComputedStyle: () => ({ zoom: "0.8" }), requestAnimationFrame: () => 1, cancelAnimationFrame() {},
    setTimeout: timeoutImpl, clearTimeout: clearImpl, setImmediate,
    sessionStorage: { length: 0, removeItem() {} }, fetch: fetchImpl,
    navigator: { mediaDevices: { enumerateDevices: async () => [
      { kind: "audioinput", deviceId: "m1", label: "Built-in mic" }, { kind: "audioinput", deviceId: "m2", label: "USB mic" },
      { kind: "audiooutput", deviceId: "s1", label: "Speakers" }] } },
    document: Object.assign(doc, { head: Object.assign(doc.head, {
      appendChild(s) { scripts++; s.parentNode = doc.head;
        const ok = outcomes.shift();
        setImmediate(() => { if (ok) { win.SignalWire = { SignalWire: function () { return { dial: (...a) => { dialCount++; return dialImpl(...a); }, disconnect() {} }; },
          StaticCredentialProvider: function () {} }; s.onload(); } else s.onerror(); }); } }) }),
  };
  Object.assign(win, sandbox); win.window = win;
  vm.createContext(sandbox);
  vm.runInContext(src, sandbox);
  const opener = doc.createElement("button");
  opener.focus();
  const modalNow = () => doc.body.children.find((c) => c.classList.contains("hcw-modal"));
  const startArgs = { rootElement: doc.createElement("div"), step: "staging-tools", mode: "video",
    ...extra, onState: (n, m) => { events.push([n, m]); if (n === "starting") out.modalAtStarting = !!modalNow(); } };
  const startP = win[kind].start(startArgs);
  if (!noAwait) await startP;
  if (after) await after({ out, win, doc, modalNow, opener, wait, find, startArgs, startP, timers, fire, handlers, dials: () => dialCount });
  await wait(30);
  out.modalGoneAfter = !modalNow();
  out.bodyLocked = doc.body.classList.contains("hcw-modal-open");
  out.focusReturned = doc.activeElement === opener;
  out.scriptsInjected = scripts;
  out.keyListeners = doc.listenerCount();
  return out;
}

function fakeCall(extra = {}) {
  const track = { kind: "audio", enabled: true, stop() {} };
  let cb;
  const call = Object.assign({
    status$: { subscribe: (f) => { cb = f; } }, hangup() { call.hungup = true; },
    remoteStream: { id: "remote" }, peer: { instance: { getReceivers: () => [], getSenders: () => [{ track }], addEventListener() {} } },
    emit: (s) => cb(s), track }, extra);
  return call;
}

(async () => {
  const out = [];
  const denied = async () => { throw Object.assign(new Error("Permission denied"), { name: "NotAllowedError" }); };
  out.push(await scenario("sdk-fails-twice", { scriptOutcomes: [false, false] }));
  out.push(await scenario("sdk-fails-once-then-loads", { scriptOutcomes: [false, true], dialImpl: denied }));
  out.push(await scenario("token-503", { fetchImpl: async () => ({ ok: false, status: 503, json: async () => ({}) }), scriptOutcomes: [] }));
  out.push(await scenario("token-network-error", { fetchImpl: async () => { throw new TypeError("Failed to fetch"); }, scriptOutcomes: [] }));
  out.push(await scenario("mic-denied", { dialImpl: denied }));

  // A full call: connect, devices, mute, mic switch, focus trap, Esc.
  const call = fakeCall({ updateMicrophone: async function (c) { call.micSwitchedTo = c.deviceId.exact; } });
  let ui = {};
  const full = await scenario("full-call", {
    dialImpl: async () => call,
    after: async ({ out, doc, modalNow, opener, wait, find }) => {
      call.emit("connected");
      await wait(20);
      const m = modalNow();
      const q = (c) => find(m, c);
      ui = {
        role: m.attrs.role, ariaModal: m.attrs["aria-modal"], labelledby: m.attrs["aria-labelledby"],
        title: q("hcw-modal-title").textContent, status: q("hcw-modal-status").textContent,
        poster: !!find(m, "hcw-poster-sub"), hasVideo: !!doc.body && !!(function f(n) { return n.tag === "video" || n.children.some(f); })(m),
        micOptions: q("hcw-mic").children.length, micVisible: !q("hcw-mic").parentNode.hidden,
        spkOptions: q("hcw-spk").children.length, spkVisible: !q("hcw-spk").parentNode.hidden,
        meters: m.children[0].children.length && ["remote", "mic"].every((k) => !!(function f(n) { return n.attrs && n.attrs["data-meter"] === k || n.children.some(f); })(m)),
        focusOnEnd: doc.activeElement === q("hcw-end"), zoomVar: m.style["--hcw-z"],
      };
      // mute
      q("hcw-mute").click();
      ui.muted = { track: call.track.enabled, label: q("hcw-mute").textContent, aria: q("hcw-mute").attrs["aria-pressed"], status: q("hcw-modal-status").textContent };
      q("hcw-mute").click();
      ui.unmuted = call.track.enabled;
      // switch mic
      q("hcw-mic").value = "m2"; q("hcw-mic").listeners.change(); await wait(5);
      ui.micSwitchedTo = call.micSwitchedTo;
      // speaker
      q("hcw-spk").value = "s1"; q("hcw-spk").listeners.change(); await wait(5);
      // focus trap: Tab from the last control wraps to the first; Shift+Tab from the first wraps to the last
      q("hcw-end").focus();
      const t1 = doc.key("Tab"); ui.tabWrapFocus = doc.activeElement === q("hcw-mic") && t1.prevented;
      const t2 = doc.key("Tab", { shiftKey: true }); ui.shiftTabWrapFocus = doc.activeElement === q("hcw-end") && t2.prevented;
      // starting the other kind replaces this modal rather than stacking another
      doc.key("Escape");
      ui.afterEsc = { status: q("hcw-modal-status").textContent, stillOpen: !!modalNow(), hungUp: !!call.hungup, endDisabled: q("hcw-end").disabled };
      await wait(40);
      ui.closedAfterDelay = !modalNow();
    } });
  full.ui = ui;
  out.push(full);

  // Voice (audio) is inline: a live row in the card's call area, no modal.
  const icall = fakeCall({ updateMicrophone: async function (c) { icall.micSwitchedTo = c.deviceId.exact; } });
  let inl = {};
  let levels = 0;
  const orbCanvas = { width: 144, height: 144, cleared: 0, getContext() { return new Proxy({}, { get: (o, k) => (k === "clearRect" ? () => { orbCanvas.cleared++; } : () => {}), set: () => true }); } };
  const inline = await scenario("inline-call", {
    extra: { mode: "audio", orbCanvas, onLevels: (l) => { levels = l; } },
    dialImpl: async () => icall,
    after: async ({ out, doc, modalNow, wait, find, startArgs, win, opener }) => {
      const root = startArgs.rootElement;
      inl.rootClassBefore = root.classList.contains("hcw-inline");
      const bar = find(root, "hcw-callbar");
      inl.hiddenWhileConnecting = bar.hidden === true;
      icall.emit("connected");
      await wait(20);
      const q = (c) => find(root, c);
      inl.visible = bar.hidden === false;
      inl.noModal = !modalNow();
      inl.lanes = ["remote", "mic"].every((k) => !!(function f(n) { return (n.attrs && n.attrs["data-wave"] === k) || n.children.some(f); })(root));
      inl.noVideoOrPoster = !find(root, "hcw-poster") && !(function f(n) { return n.tag === "video" || n.children.some(f); })(root);
      inl.micOptions = q("hcw-select").children.length;
      inl.pillsVisible = [...root.children[0].children[2].children].slice(1).map((p) => !p.hidden);
      const mute = q("hcw-mute-toggle");
      mute.click();
      inl.muted = { track: icall.track.enabled, aria: mute.attrs["aria-pressed"], label: mute.attrs["aria-label"] };
      mute.click();
      inl.unmuted = { track: icall.track.enabled, aria: mute.attrs["aria-pressed"], label: mute.attrs["aria-label"] };
      const sel = q("hcw-select"); sel.value = "m2"; sel.listeners.change(); await wait(5);
      inl.micSwitchedTo = icall.micSwitchedTo;
      inl.focusUntouched = doc.activeElement === opener;
      win.HelpCall.setMuted(true);
      inl.setMuted = !icall.track.enabled;
      win.HelpCall.end();
      inl.rowGoneImmediately = root.children.length === 0 && !root.classList.contains("hcw-inline");
      inl.hungUp = !!icall.hungup;
      inl.levels = typeof levels === "object" && typeof levels.remote === "number" && typeof levels.mic === "number";
      inl.orbDrawnAndCleared = orbCanvas.cleared >= 2;
    } });
  inline.inl = inl;
  out.push(inline);

  // Dial options, token URLs and one live call across modes: voice, then video (modal), then voice again.
  const seen = {};
  const urls = [];
  const trackUrl = async (u) => { urls.push(u); return okToken(); };
  const ca = fakeCall(), cb = fakeCall(), cc = fakeCall();
  let dials = 0;
  const sup = await scenario("modes", {
    fetchImpl: trackUrl, extra: { mode: "audio" },
    dialImpl: async (dest, o) => { dials++; seen[dials] = o; seen["dest" + dials] = dest; return [null, ca, cb, cc][dials]; },
    after: async ({ out, win, doc, modalNow, wait, find, startArgs }) => {
      ca.emit("connected"); await wait(10);
      const root = startArgs.rootElement;
      seen.inline = !modalNow() && !!find(root, "hcw-callbar") && root.classList.contains("hcw-inline");
      seen.pills = !!find(root, "hcw-pill") && !find(root, "hcw-poster");
      // video starts: the voice call is hung up and its row removed first, never two live calls
      await win.HelpCall.start({ mode: "video", step: "staging-hello", onState() {} });
      await wait(5);
      seen.voiceHungUp = !!ca.hungup;
      seen.voiceRowGone = root.children.length === 0 && !root.classList.contains("hcw-inline");
      seen.videoModal = !!modalNow();
      cb.emit("connected"); await wait(10);
      seen.videoPoster = !!find(modalNow(), "hcw-poster-name") && find(modalNow(), "hcw-poster-name").textContent;
      // voice again: the video call is hung up
      const root2 = doc.createElement("div");
      await win.HelpCall.start({ mode: "audio", step: "staging-complete", rootElement: root2, onState() {} });
      await wait(5);
      seen.videoHungUp = !!cb.hungup;
      seen.secondRow = !!find(root2, "hcw-callbar");
      win.HelpCall.end();
    } });
  const pick = (o) => o && { audio: o.audio && Object.keys(o.audio).length ? true : o.audio, video: o.video, receiveVideo: o.receiveVideo, negotiateVideo: o.negotiateVideo, uv: o.userVariables };
  sup.seen = { dial1: pick(seen[1]), dial2: pick(seen[2]), dial3: pick(seen[3]), dest1: seen.dest1,
    inline: seen.inline, pills: seen.pills, voiceHungUp: seen.voiceHungUp, voiceRowGone: seen.voiceRowGone,
    videoModal: seen.videoModal, videoPoster: seen.videoPoster, videoHungUp: seen.videoHungUp, secondRow: seen.secondRow, urls };
  out.push(sup);

  // A 503 carries the server's own sentence; it is what the page shows.
  out.push(await scenario("token-503-message", { scriptOutcomes: [],
    fetchImpl: async () => ({ ok: false, status: 503, json: async () => ({ error: "This version is offline right now." }) }) }));

  // Start twice: exactly one modal, the first call hung up.
  const c1 = fakeCall(), c2 = fakeCall();
  let n = 0;
  out.push(await scenario("restart-replaces-modal", { dialImpl: async () => (++n === 1 ? c1 : c2),
    after: async ({ out, win, doc, wait, startArgs }) => {
      await win.HelpCall.start(startArgs);
      out.modalCount = doc.body.children.filter((c) => c.classList.contains("hcw-modal")).length;
      out.firstHungUp = !!c1.hungup;
      win.HelpCall.end(); await wait(1);
    } }));

  // ---- Ghost-call paths ----
  const deferred = () => { let res, rej; const p = new Promise((a, b) => { res = a; rej = b; }); return { p, res, rej }; };
  const kinds = (r) => r.events.map((e) => e[0]);

  // end() while the token fetch is pending: nothing is dialed, no SDK is loaded, no error.
  const tokenGate = deferred();
  out.push(await scenario("end-during-token-fetch", { noAwait: true, scriptOutcomes: [],
    fetchImpl: () => tokenGate.p,
    after: async ({ win, wait, startP, out }) => {
      win.HelpCall.end();
      tokenGate.res({ ok: true, status: 200, json: async () => ({ token: "t", destination: "/public/x" }) });
      await startP; await wait(5);
    } }));

  // A dial that resolves after end(): the late call is hung up, never adopted.
  const lateCall = fakeCall();
  const dialGate = deferred();
  out.push(await scenario("dial-resolves-after-end", { noAwait: true, dialImpl: () => dialGate.p,
    after: async ({ win, wait, startP, out }) => {
      await wait(10);
      win.HelpCall.end();
      dialGate.res(lateCall);
      await startP; await wait(5);
      out.lateHungUp = !!lateCall.hungup;
    } }));

  // A timed-out dial retries once with a fresh client and then connects.
  const rc = fakeCall();
  let rn = 0;
  out.push(await scenario("dial-timeout-retry", { scriptOutcomes: [true],
    dialImpl: async () => { if (++rn === 1) throw Object.assign(new Error("Dial timeout"), { name: "TimeoutError" }); return rc; },
    after: async ({ win, wait, out, dials }) => {
      await wait(40);
      out.dialsAfterRetry = dials();
      rc.emit("connected"); await wait(10);
      win.HelpCall.end();
    } }));

  // end() during the 1.5 s retry delay: no second dial, no error.
  out.push(await scenario("end-during-retry-delay", { noAwait: true,
    dialImpl: async () => { throw Object.assign(new Error("Dial timeout"), { name: "TimeoutError" }); },
    after: async ({ win, wait, startP, out, dials }) => {
      await startP;
      win.HelpCall.end();
      await wait(40);
      out.dialsTotal = dials();
    } }));

  // Dial never reaches "connected": the 30 s connect timeout errors once and hangs up.
  const nc = fakeCall();
  out.push(await scenario("connect-timeout", { fakeTimers: true, dialImpl: async () => nc,
    after: async ({ fire, out, timers }) => {
      out.timerMs = timers.map((t) => t.ms);
      out.fired = fire(30000);
      out.hungUp = !!nc.hungup;
    } }));

  // The 10-minute cap is armed before the dial resolves (a dial that hangs still gets capped),
  // and a connected call is ended by it with a hang-up.
  const gc = fakeCall();
  out.push(await scenario("auto-hangup", { fakeTimers: true, dialImpl: async () => gc,
    after: async ({ fire, wait, out, timers }) => {
      out.capArmedBeforeConnect = timers.some((t) => t.ms === 600000 && t.live);
      gc.emit("connected"); await wait(10);
      out.connectTimerCleared = !timers.some((t) => t.ms === 30000 && t.live);
      out.fired = fire(600000);
      out.hungUp = !!gc.hungup;
    } }));

  // pagehide hangs up and tells the page, so its button resets after bfcache.
  const pc = fakeCall();
  out.push(await scenario("pagehide", { dialImpl: async () => pc,
    after: async ({ handlers, out, wait }) => {
      pc.emit("connected"); await wait(10);
      handlers.pagehide();
      out.hungUp = !!pc.hungup;
    } }));

  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
