// Harbor & Pine claims intake.
// The server owns the claim: which question comes next, which answer control fits it,
// and what has been recorded. This page renders that state and sends answers back,
// by text chat or, during a browser call, typed into the live call.
(function () {
  "use strict";

  const STORE = "hp-claim";
  const MAX_CALL_MS = 310 * 1000;   // the agent hard-stops at 300s; the page hangs up shortly after
  const $ = (id) => document.getElementById(id);
  const thread = $("thread"), input = $("input"), composer = $("composer"), talkBtn = $("talk");
  const callbar = $("callbar"), callStatus = $("callStatus"), callTimer = $("callTimer"), endBtn = $("endCall");

  let cfg = null;
  let state = load();
  let items = [];            // everything drawn in the thread, archived across legs
  let busy = false;
  let lastClaim = null;
  let doneBefore = new Set();
  let rtc = null, client = null, live = false;
  let subs = [];             // every SDK subscription for the current call, dropped in teardown()
  let ticker = null, poller = null, hangTimer = null, finishing = null;

  // ── storage ──
  function load() { try { return JSON.parse(sessionStorage.getItem(STORE)) || {}; } catch { return {}; } }
  function save() { try { sessionStorage.setItem(STORE, JSON.stringify(state)); } catch { /* storage blocked */ } }

  // ── wire ──
  async function post(path, body, keyed = true) {
    const headers = { "Content-Type": "application/json" };
    if (keyed) headers.Authorization = `Bearer ${cfg.key}`;
    let res;
    try {
      res = await fetch(path, { method: "POST", headers, credentials: "same-origin",
        body: JSON.stringify({ handle: state.handle || undefined, ...body }) });
    } catch { return { status: 0, data: { error: "network error" } }; }
    const minted = res.headers.get("X-Chat-Handle");
    if (minted) { state.handle = minted; save(); }
    const text = await res.text();
    let data; try { data = JSON.parse(text); } catch { data = { error: text || `HTTP ${res.status}` }; }
    return { status: res.status, data };
  }
  const gw = (suffix = "") => cfg.gateway.replace(/\/+$/, "") + (suffix ? `/${suffix}` : "");
  const chat = (body) => post(gw(), { ...body, user_meta_data: { metadata: { page: { url: location.href, title: document.title } } } });
  const gone = ({ status, data }) => status === 403 || (data && data.error && data.error.code === -32001);

  // ── thread ──
  function draw(it) {
    let el;
    if (it.k === "msg") {
      el = document.createElement("div");
      el.className = `row ${it.role === "user" ? "user" : "agent"}${it.typed ? " typed" : ""}`;
      if (it.role !== "user") {
        const av = document.createElement("div");
        av.className = "avatar"; av.textContent = "R"; av.setAttribute("aria-hidden", "true");
        el.appendChild(av);
      }
      const b = document.createElement("div");
      b.className = "bubble"; b.textContent = it.text;
      el.appendChild(b);
    } else {
      el = document.createElement("div");
      el.className = `note${it.error ? " error" : ""}`;
      el.textContent = it.text;
    }
    thread.appendChild(el);
    items.push(it);
    scroll();
  }
  const say = (role, text, typed) => draw({ k: "msg", role, text, typed: !!typed });
  const note = (text, error) => draw({ k: "note", text, error: !!error });
  function scroll() { thread.scrollTop = thread.scrollHeight; }
  let typingEl = null;
  function typing(on) {
    if (on && !typingEl) {
      typingEl = document.createElement("div");
      typingEl.className = "row agent";
      typingEl.innerHTML = '<div class="avatar" aria-hidden="true">R</div><div class="bubble typing" aria-label="Riley is typing"><i></i><i></i><i></i></div>';
      thread.appendChild(typingEl); scroll();
    } else if (!on && typingEl) { typingEl.remove(); typingEl = null; }
  }
  function archive() { state.archive = items.slice(-200); save(); }

  // ── claim card ──
  const CHECK = '<svg class="check" viewBox="0 0 22 22" aria-hidden="true"><circle cx="11" cy="11" r="11"/><path d="M6.5 11.4 9.6 14.4 15.6 8"/></svg>';
  async function refreshClaim() {
    if (!state.handle) return;
    const r = await post("/api/insurance/claim", {});
    if (r.status === 200 && r.data && Array.isArray(r.data.fields)) renderClaim(r.data);
  }
  function renderClaim(c) {
    const list = $("fields");
    const done = c.fields.filter((f) => f.status === "done").length;
    list.innerHTML = "";
    c.fields.forEach((f) => {
      const li = document.createElement("li");
      const justDone = f.status === "done" && !doneBefore.has(f.id) && lastClaim !== null;
      li.className = `field ${f.status}${justDone ? " just-done" : ""}`;
      const st = document.createElement("span");
      st.className = "state";
      st.innerHTML = f.status === "done" ? CHECK : '<span class="ring"></span>';
      const body = document.createElement("div");
      const name = document.createElement("div"); name.className = "name"; name.textContent = f.label;
      body.appendChild(name);
      if (f.status === "done" && f.display) {
        const v = document.createElement("div"); v.className = "value"; v.textContent = f.display;
        body.appendChild(v);
      }
      li.append(st, body);
      list.appendChild(li);
    });
    doneBefore = new Set(c.fields.filter((f) => f.status === "done").map((f) => f.id));
    $("progressBar").style.width = `${c.claim ? 100 : Math.round((done / c.fields.length) * 100)}%`;
    $("claimMeta").textContent = c.claim ? "Filed" : `In progress: ${done} of ${c.fields.length} details`;

    const alert = $("alert");
    if (c.alert && c.alert.text) { alert.hidden = false; alert.textContent = c.alert.text; } else { alert.hidden = true; }

    const filed = $("filed");
    if (c.claim && c.claim.number) {
      filed.hidden = false;
      filed.innerHTML = "";
      const k = document.createElement("div"); k.className = "k"; k.textContent = "Claim number";
      const n = document.createElement("div"); n.className = "num"; n.textContent = c.claim.number;
      const ul = document.createElement("ul");
      (c.claim.next_steps || []).forEach((s) => { const li = document.createElement("li"); li.textContent = s; ul.appendChild(li); });
      filed.append(k, n, ul);
      // The filed claim is the payoff: bring it into view the first time it appears.
      if (!lastClaim || !lastClaim.claim) {
        setTimeout(() => filed.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "nearest" }), 150);
      }
    } else { filed.hidden = true; }

    const changed = !lastClaim || JSON.stringify(lastClaim.next) !== JSON.stringify(c.next);
    lastClaim = c;
    if (changed || !thread.querySelector(".answers")) renderAnswers(c.next);
  }

  // ── answer cards: the right control for the current question ──
  const ICON_YES = '<svg viewBox="0 0 24 24"><path d="M5 12.5 10 17 19 7.5" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const ICON_NO = '<svg viewBox="0 0 24 24"><path d="M6.5 6.5 17.5 17.5M17.5 6.5 6.5 17.5" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/></svg>';
  function renderAnswers(next) {
    thread.querySelectorAll(".answers").forEach((el) => el.remove());
    if (!next || !next.ui || busy) return;
    const ui = next.ui;
    const box = document.createElement("div");
    box.className = "answers";
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", next.question || "Answer options");
    const pick = (el, text) => {
      box.classList.add("chosen"); el.classList.add("picked");
      setTimeout(() => { box.classList.add("gone"); setTimeout(() => box.remove(), 260); answer(text, next.field); }, 320);
    };
    const button = (cls, html, text) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = cls; b.innerHTML = html;
      b.addEventListener("click", () => pick(b, text));
      return b;
    };
    if (ui.type === "yesno") {
      const [y, n] = ui.options && ui.options.length === 2 ? ui.options : ["Yes", "No"];
      box.append(button("yn yes", `${ICON_YES}<span></span>`, y), button("yn no", `${ICON_NO}<span></span>`, n));
      box.querySelector(".yes span").textContent = y; box.querySelector(".no span").textContent = n;
    } else if (ui.type === "choice") {
      (ui.options || []).forEach((o) => { const b = button("chip", "", o); b.textContent = o; box.appendChild(b); });
    } else if (ui.type === "select") {
      const wrap = document.createElement("div"); wrap.className = "picker";
      const sel = document.createElement("select"); sel.setAttribute("aria-label", next.question || "Choose one");
      const ph = document.createElement("option"); ph.value = ""; ph.textContent = ui.placeholder || "Choose one…"; sel.appendChild(ph);
      (ui.options || []).forEach((o) => { const op = document.createElement("option"); op.value = o; op.textContent = o; sel.appendChild(op); });
      const go = document.createElement("button"); go.type = "button"; go.className = "go"; go.textContent = "Send"; go.disabled = true;
      sel.addEventListener("change", () => { go.disabled = !sel.value; });
      go.addEventListener("click", () => sel.value && pick(go, sel.value));
      wrap.append(sel, go); box.appendChild(wrap);
    } else if (ui.type === "datetime") {
      (ui.options && ui.options.length ? ui.options : ["Today", "Yesterday"]).forEach((o) => {
        const b = button("chip", "", o); b.textContent = o; box.appendChild(b);
      });
      const wrap = document.createElement("div"); wrap.className = "picker";
      const dt = document.createElement("input"); dt.type = "datetime-local"; dt.setAttribute("aria-label", "Pick a date and time");
      const now = new Date(); now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
      dt.max = now.toISOString().slice(0, 16);
      const go = document.createElement("button"); go.type = "button"; go.className = "go"; go.textContent = "Send"; go.disabled = true;
      dt.addEventListener("input", () => { go.disabled = !dt.value; });
      go.addEventListener("click", () => {
        if (!dt.value) return;
        const d = new Date(dt.value);
        const text = d.toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
        pick(go, text);
      });
      wrap.append(dt, go); box.appendChild(wrap);
    } else if (ui.type === "text") {
      const l = document.createElement("div"); l.className = "label";
      l.textContent = ui.placeholder ? `Type it below, for example: ${ui.placeholder}` : "Type your answer below.";
      box.appendChild(l);
      input.placeholder = ui.placeholder || "Type your answer…";
    }
    if (ui.type !== "text") input.placeholder = "Or type your answer…";
    if (!box.childElementCount) return;
    thread.appendChild(box);
    scroll();
  }

  // ── turns ──
  async function start() {
    typing(true);
    const r = await chat({ method: "start" });
    typing(false);
    if (r.status === 200 && !r.data.error) {
      if (r.data.greeting) say("assistant", r.data.greeting);
    } else if (gone(r)) {
      delete state.handle; save(); return start();
    } else { note(failText(r), true); }
    await refreshClaim();
  }
  function failText({ status, data }) {
    if (status === 429) return "Lots of claims coming in right now. Please try again in a minute.";
    if (status === 0) return "Can't reach Harbor & Pine right now. Check your connection.";
    return "Something went wrong on our side. Please try again.";
  }
  // A tapped card is recorded by the claim machine first, in code, so the card
  // and the safety pause never depend on the model choosing to call its tool.
  async function recordTap(field, text) {
    if (!field || field === "change") return;
    const r = await post("/api/insurance/answer", { field, value: text });
    if (r.status === 200 && r.data && r.data.state) renderClaim(r.data.state);
  }
  async function answer(text, field) {
    if (!text || busy) return;
    if (state.call) return sayIntoCall(text, field);
    busy = true; setBusy(true);
    await recordTap(field, text);
    thread.querySelectorAll(".answers").forEach((el) => el.remove());
    say("user", text);
    typing(true);
    let r = await chat({ method: "chat", message: text });
    if (gone(r)) {
      note("That conversation timed out. Starting a new claim.");
      delete state.handle; state.archive = []; save(); lastClaim = null; doneBefore = new Set();
      await start(); typing(true);
      r = await chat({ method: "chat", message: text });
    }
    typing(false);
    const reply = r.data && r.data.result && r.data.result.response;
    busy = false; setBusy(false);
    if (r.status === 200 && reply) say("assistant", reply); else note(failText(r), true);
    await refreshClaim();
    input.focus();
  }
  function setBusy(on) { composer.querySelector(".send").disabled = on; }

  // ── voice: the same claim continues on a browser call ──
  function nonce() {
    const b = new Uint8Array(24); crypto.getRandomValues(b);
    return btoa(String.fromCharCode(...b)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  async function startCall() {
    if (state.call || busy || !state.handle) return;
    busy = true; talkBtn.disabled = true;
    showCall("Connecting you to Riley…", false);
    note("Moving your claim to a voice call. Answer out loud, or keep tapping the cards.");
    try {
      const esc = await post(gw("escalate"), {}, false);
      if (esc.status !== 200) throw new Error("This claim can't move to a call right now.");
      state.call = { nonce: nonce(), startedAt: Date.now() };
      archive();
      const tok = await post(gw("call-token"), {});
      if (tok.status !== 200 || !tok.data.token) throw new Error(tok.status === 429 ? "Call limit reached for now. Try again later." : "Couldn't start the call.");
      const SW = window.SignalWire;
      if (!SW || !SW.SignalWire || !SW.StaticCredentialProvider) throw new Error("The calling library didn't load.");
      // @signalwire/js v4 (rc line). Constructed at click time through
      // window.SignalWire.SignalWire, which /apps/_bridge.js has subclassed: it
      // clears the stale same-origin session cache and relays user_event frames.
      client = new SW.SignalWire(new SW.StaticCredentialProvider({ token: tok.data.token }));
      await connected(client);
      // Address first, options second.
      rtc = await client.dial(tok.data.address, {
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          // Off, like every other Showcase dial site: AGC rides the level
          // mid-sentence and the ASR pipeline reads that as word boundaries.
          autoGainControl: false,
        },
        video: false,
        receiveAudio: true,
        receiveVideo: false,
        userVariables: { handoff_nonce: state.call.nonce, chat_handle: state.handle,
          metadata: { page: { url: location.href, title: document.title } }, capabilities: { chat_handoff: false } },
      });
      playRemote(rtc);
      subs.push(rtc.status$.subscribe({
        next: (st) => {
          if (st === "connected") { if (!live) goLive(); }
          else if (st === "disconnected" || st === "failed" || st === "destroyed") finishCall();
        },
        complete: () => finishCall(),
        error: () => finishCall(),
      }));
      hangTimer = setTimeout(() => finishCall(), MAX_CALL_MS);
      poller = setInterval(refreshClaim, 1500);
    } catch (err) {
      note(err && err.message ? err.message : "The call didn't connect.", true);
      if (state.call) await finishCall(); else hideCall();
    } finally { busy = false; }
  }
  // isConnected$ replays its current value on subscribe; resolve on the first
  // true, and time out rather than hang if the socket never comes up.
  function connected(c) {
    return new Promise((resolve, reject) => {
      let done = false, sub = null;
      const finish = (fn, v) => {
        if (done) return; done = true; clearTimeout(timer);
        setTimeout(() => { try { sub && sub.unsubscribe(); } catch { /* ignore */ } }, 0);
        fn(v);
      };
      const timer = setTimeout(() => finish(reject, new Error("Couldn't reach the calling service.")), 15000);
      sub = c.isConnected$.subscribe({
        next: (ok) => { if (ok) finish(resolve); },
        error: (e) => finish(reject, e),
      });
    });
  }
  // v4 has no rootElement option, so play Riley's audio from the remote stream ourselves.
  function playRemote(call) {
    const el = document.createElement("audio");
    el.autoplay = true;
    $("media").appendChild(el);
    subs.push(call.remoteStream$.subscribe((stream) => {
      if (!stream || el.srcObject === stream) return;
      el.srcObject = stream;
      el.play().catch(() => { /* the click that started the call allows playback */ });
    }));
  }
  function goLive() {
    live = true;
    state.call.liveAt = state.call.liveAt || Date.now(); save();
    showCall("On a call with Riley", true);
    clearInterval(ticker);
    const tick = () => {
      if (!state.call) return;
      const s = Math.floor((Date.now() - state.call.liveAt) / 1000);
      callTimer.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    };
    tick(); ticker = setInterval(tick, 1000);
  }
  async function sayIntoCall(text, field) {
    if (!live) { note("The call isn't connected yet.", true); return; }
    say("user", text, true);
    await recordTap(field, text);
    const r = await post(gw("say"), { nonce: state.call.nonce, text }, false);
    if (r.status !== 200) note("That answer didn't reach the call.", true);
    setTimeout(refreshClaim, 1200);
  }
  function teardown() {
    clearTimeout(hangTimer); clearInterval(ticker); clearInterval(poller);
    const r = rtc, c = client, s = subs;
    rtc = client = null; subs = [];
    // Unsubscribe first, so the hangup's own "disconnected" does not re-enter finishCall().
    s.forEach((x) => { try { x.unsubscribe(); } catch { /* ignore */ } });
    try { r && r.hangup(); } catch { /* ignore */ }
    try { c && c.disconnect(); } catch { /* ignore */ }
    $("media").innerHTML = "";
  }
  function finishCall() {
    if (finishing) return finishing;
    if (!state.call) return Promise.resolve();
    finishing = (async () => {
      const call = state.call, wasLive = live;
      teardown();
      showCall("Wrapping up the call…", false, true);
      let handle = null;
      if (call.nonce) { const r = await post(gw("handoff"), { nonce: call.nonce }, false); handle = r.status === 200 && r.data.handle; }
      if (!handle) { const r = await post(gw("resume"), {}); handle = r.status === 200 && r.data.handle; }
      delete state.call; live = false; hideCall();
      if (wasLive && call.liveAt) {
        const s = Math.floor((Date.now() - call.liveAt) / 1000);
        note(`Call ended (${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}). Back to chat.`);
      } else { note("Back to chat."); }
      if (handle) state.handle = handle; else delete state.handle;
      archive();
      await start();
      finishing = null;
    })();
    return finishing;
  }
  function showCall(text, isLive, wrapping) {
    callbar.hidden = false; callbar.classList.toggle("live", !!isLive);
    callStatus.textContent = text; endBtn.disabled = !!wrapping;
    endBtn.textContent = wrapping ? "Ending…" : "End call";
    talkBtn.disabled = true;
  }
  function hideCall() { callbar.hidden = true; callTimer.textContent = ""; talkBtn.disabled = false; }

  // ── wiring ──
  composer.addEventListener("submit", (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    thread.querySelectorAll(".answers").forEach((el) => el.remove());
    answer(text);
  });
  talkBtn.addEventListener("click", startCall);
  endBtn.addEventListener("click", () => { endBtn.disabled = true; finishCall(); });
  $("collapse").addEventListener("click", (e) => {
    const claim = $("claim"), collapsed = claim.classList.toggle("collapsed");
    e.currentTarget.textContent = collapsed ? "Show" : "Hide";
    e.currentTarget.setAttribute("aria-expanded", String(!collapsed));
  });
  window.addEventListener("pagehide", () => { try { rtc && rtc.hangup(); } catch { /* ignore */ } });

  // ── boot ──
  (async () => {
    try {
      const r = await fetch("/api/insurance/config", { credentials: "same-origin" });
      if (!r.ok) throw new Error();
      cfg = await r.json();
    } catch {
      note("The claims service isn't available right now. Reload to try again.", true);
      return;
    }
    const p = cfg.policy || {};
    const pol = $("policy");
    pol.innerHTML = "";
    const who = document.createElement("b"); who.textContent = p.holder || "Policyholder";
    pol.append(who, document.createElement("br"), document.createTextNode(`${p.vehicle || ""}${p.number ? `, policy ${p.number}` : ""}`));
    (state.archive || []).forEach(draw);
    if (state.call) { await finishCall(); talkBtn.disabled = false; return; }  // a refresh ended the call
    if (state.handle) {
      const r = await chat({ method: "log" });
      const msgs = r.status === 200 && Array.isArray(r.data.messages) ? r.data.messages : null;
      if (msgs && msgs.length) {
        msgs.filter((m) => (m.role === "user" || m.role === "assistant") && m.content).forEach((m) => say(m.role, m.content));
        await refreshClaim();
      } else { delete state.handle; state.archive = []; save(); thread.innerHTML = ""; items = []; await start(); }
    } else { await start(); }
    talkBtn.disabled = false;
    input.focus();
  })();
})();
