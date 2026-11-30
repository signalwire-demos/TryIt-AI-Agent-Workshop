// Thin adapter over the shared ShowcaseCall lifecycle: only the
// concierge-specific app events and post-call polling live here.
// Registered as a shell demo module (init/teardown) so the app-shell can
// mount it into a fragment and tear it down — hanging up any live or
// in-flight call — before switching to another demo.
//
// Every recommendable pillar renders something: pillars with their own demo
// pages become link cards; capability pillars shown live during the tour
// (Beyond AI, post-call intelligence) become a short explanatory note, so the
// panel is never empty when the guide recommends one.
const PILLAR_EXPERIENCES = {
  ai_agents: {
    label: 'AI agents at work',
    items: [
      { key: 'guacamole', title: 'Order at the drive-thru' },
      { key: 'ginos', title: "Gino's Pizza" },
      { key: 'bobbys', title: "Bobby's Table" },
    ],
  },
  beyond_ai: {
    label: 'Beyond AI',
    note: 'Ask me to hand you to a demo and I take the call back. One platform routes it all.',
  },
  observability: {
    label: 'Post-call intelligence',
    note: 'When this call ends, the structured data it captured appears below.',
  },
};

window.SHOWCASE_DEMOS = window.SHOWCASE_DEMOS || {};
window.SHOWCASE_DEMOS["concierge"] = {
  init(mount) {
    const $ = (id) => mount.querySelector('#' + id);
    // Handle to the post-call polling timer so teardown can cancel it.
    let capturedTimer = null;
    // Set by destroy() so any poll callback already in flight (disconnect()
    // is async; its onDisconnect fires on a later tick, after destroy() has
    // already cleared capturedTimer) knows not to (re)start the loop.
    let destroyed = false;
    // Handoff banner: set when a `handoff` user_event fires, cleared by any
    // later user_event (proof the far agent picked up) or by teardown. If it
    // is still armed when onDisconnect fires, the transfer dropped the call.
    let handoffTimer = null;

    function clearHandoffTimer() {
      if (handoffTimer) { clearTimeout(handoffTimer); handoffTimer = null; }
    }

    function showRecommended(pillars) {
      const panel = $('recommended-panel');
      const list = $('recommended-list');
      if (!panel || !list) return;
      const seen = new Set();
      list.innerHTML = '';
      (pillars || []).forEach((p) => {
        const def = PILLAR_EXPERIENCES[p];
        if (!def) return;
        (def.items || []).forEach((x) => {
          if (seen.has(x.key)) return;
          seen.add(x.key);
          const a = document.createElement('a');
          a.className = 'recommended-card';
          a.href = '/experiences/' + x.key;
          a.addEventListener('click', (ev) => { if (window.__shell) { ev.preventDefault(); window.__shell.show(x.key); } });
          a.textContent = x.title;
          list.append(a);
        });
        if (def.note && !seen.has('note:' + p)) {
          seen.add('note:' + p);
          const div = document.createElement('div');
          div.className = 'recommended-note';
          const strong = document.createElement('strong');
          strong.textContent = def.label + ' ';
          div.append(strong, document.createTextNode(def.note));
          list.append(div);
        }
      });
      panel.hidden = list.children.length === 0;
    }

    function showHandoff(e) {
      const banner = $('handoff-banner');
      const text = $('handoff-text');
      if (!banner || !text) return;
      banner.classList.remove('is-err');
      text.textContent = `You are being connected to ${e.title || e.to}. ` +
        `Your guide will resume when you are done.`;
      banner.hidden = false;
      // Arm the drop timer: if the call disconnects before any later
      // user_event proves the far agent picked up, the hand-off failed.
      clearHandoffTimer();
      handoffTimer = setTimeout(() => { handoffTimer = null; }, 90000);
    }

    function handleAppEvent(e) {
      if (e.type !== 'handoff') {
        const hb = $('handoff-banner');
        if (hb) hb.hidden = true;
        // Any later user_event (from the far agent) is proof the transfer
        // landed, so the drop timer no longer applies.
        clearHandoffTimer();
      }
      if (e.type === 'pillar_highlight') {
        mount.querySelectorAll('#pillar-list li').forEach((li) =>
          li.classList.toggle('active', li.dataset.pillar === e.pillar));
      } else if (e.type === 'recommendations') {
        mount.querySelectorAll('#pillar-list li').forEach((li) =>
          li.classList.toggle('active', (e.pillars || []).includes(li.dataset.pillar)));
        showRecommended(e.pillars);
      } else if (e.type === 'handoff') {
        showHandoff(e);
      } else if (e.type === 'profile_updated') {
        const box = $('profile-box');
        const dl = $('profile-fields');
        if (!box || !dl) return;
        box.hidden = false; dl.innerHTML = '';
        Object.entries(e.profile || {}).forEach(([k, v]) => {
          const dt = document.createElement('dt');
          dt.textContent = k.replaceAll('_', ' ');
          const dd = document.createElement('dd');
          dd.textContent = v;
          dl.append(dt, dd);
        });
      }
    }

    // Poll for the post-prompt payload after hangup (webhook arrives within
    // seconds). Stores the reschedule handle in capturedTimer so teardown can
    // stop the loop if the user switches demos before it resolves.
    async function pollCaptured(attemptsLeft) {
      if (destroyed) return;
      const panel = $('captured-panel');
      let call = {};
      try {
        const resp = await fetch('/api/calls/latest?experience=concierge');
        call = resp.ok ? await resp.json() : {};
      } catch (err) {
        console.error(err);
      }
      if (panel && call && (call.post_prompt_data || (call.observability && call.observability.turn_count))) {
        panel.hidden = false;
        window.renderObservability(panel, call);
        return;
      }
      if (attemptsLeft > 1 && !destroyed) {
        capturedTimer = setTimeout(() => pollCaptured(attemptsLeft - 1), 2500);
      }
    }

    const call = new ShowcaseCall({
      experience: 'concierge',
      videoContainer: $('video-container'),
      connectBtn: $('connect-btn'),
      disconnectBtn: $('disconnect-btn'),
      statusEl: $('status'),
      video: true,
      placeholderHtml: '<div class="placeholder"><video src="https://mcdn.signalwire.com/videos/2026_sigmond_idle_1080.mp4" poster="/static/sigmond.png" autoplay muted loop playsinline preload="auto" aria-label="Sigmond"></video></div>',
      connectedText: 'Connected. Say hello.',
      onEvent: handleAppEvent,
      onStateChange: (state) => {
        // A fresh redial (e.g. via the drop banner) supersedes any stale
        // error state left over from the previous call's dropped hand-off.
        if (state === 'connecting') {
          const hb = $('handoff-banner');
          if (hb && hb.classList.contains('is-err')) {
            hb.classList.remove('is-err');
            hb.hidden = true;
            hb.removeAttribute('role');
            hb.removeAttribute('tabindex');
          }
        }
      },
      onDisconnect: (wasConnected, localHangup) => {
        const hb = $('handoff-banner');
        const text = $('handoff-text');
        // Clear unconditionally so a stale 90s arming never leaks into the
        // next call. Skipping it on the local-hangup branch below would leave
        // handoffTimer armed for a call that has nothing to do with the
        // handoff that started it.
        const wasArmed = !!handoffTimer;
        clearHandoffTimer();
        if (hb && wasArmed && !localHangup) {
          // The hand-off was still armed when the call dropped: the far leg
          // died mid-transfer. Keep the banner up with error copy instead of
          // silently hiding it, and offer a way back in. Skip this when the
          // drop was a local hangup (disconnect()/destroy()) rather than a
          // remote failure — the user hanging up mid-handoff isn't a dropped
          // transfer.
          if (text) text.textContent = 'The hand-off dropped the call — click to call your guide back.';
          hb.classList.add('is-err');
          hb.hidden = false;
          hb.setAttribute('role', 'button');
          hb.setAttribute('tabindex', '0');
        } else if (hb) {
          hb.hidden = true;
          hb.classList.remove('is-err');
          hb.removeAttribute('role');
          hb.removeAttribute('tabindex');
        }
        if (wasConnected && !destroyed) pollCaptured(12);
      },
    });

    const handoffBanner = $('handoff-banner');
    if (handoffBanner) {
      const redial = () => {
        if (!handoffBanner.classList.contains('is-err')) return;
        handoffBanner.hidden = true;
        handoffBanner.classList.remove('is-err');
        handoffBanner.removeAttribute('role');
        handoffBanner.removeAttribute('tabindex');
        call.connect();
      };
      handoffBanner.addEventListener('click', redial);
      // role="button"/tabindex are added/removed alongside the is-err class
      // (see onDisconnect above) so the banner is only exposed to assistive
      // tech and the keyboard as interactive while it's actually clickable.
      handoffBanner.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'Spacebar') {
          ev.preventDefault();
          redial();
        }
      });
    }

    return {
      destroy() {
        // Hang up any live/in-flight call before the next demo mounts.
        try { call.destroy(); } catch (e) { /* already down */ }
        destroyed = true;
        clearHandoffTimer();
        if (capturedTimer) { clearTimeout(capturedTimer); capturedTimer = null; }
      },
    };
  },
};
