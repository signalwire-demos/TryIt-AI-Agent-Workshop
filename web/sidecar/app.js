// Sales Copilot: the visitor is the rep on a live browser call; a hidden
// SidecarCustomerAgent answers the far leg as a skeptical AI buyer. The
// `ai_sidecar` verb watches both legs and pushes coaching insights,
// transcript turns, and CRM/competitor lookups to this panel over a
// dedicated SSE channel (GET /api/sidecar/stream) -- entirely separate from
// the call's own WebRTC media and from the generic tool-activity console.
// ShowcaseCall handles the call lifecycle; this module owns the SSE feed and
// renders the coach surface purely from server-pushed frames (no polling).

// Tools whose results are worth a card in Context. `sidecar_skip` also comes
// back as a tool_result and is deliberately not one of them.
// get_next_move is the coach's catch-all and fires on any turn the specific
// tools do not fit, which is most of them. Leaving it out here would show an
// empty context column on a call that is in fact looking something up every
// single turn.
const CONTEXT_TOOLS = new Set(['lookup_competitor', 'get_account_status', 'get_next_move']);

// What a frame MEANS, separated from how it is drawn.
//
// One call carries many frame types -- start, turn, request, tool_call, skip,
// tool_result, utterance, stop, final, conversation_summary. A coach that is
// skipping on purpose draws nothing, and with nothing drawn the panel looks
// like a dead feed. Naming every frame stops a silent fall-through: anything
// unrecognised comes back 'unknown' rather than vanishing.
function frameKind(frame) {
  if (!frame || typeof frame.type !== 'string') return 'unknown';
  switch (frame.type) {
    case 'insight':
      return 'insight';
    case 'utterance':
    case 'transcribe.utterance':
      return 'utterance';
    case 'conversation_summary':
      return 'summary';
    case 'skip':
      return 'skip';
    // The coach evaluating a turn. Its heartbeat: proof it is reading every
    // turn even on the ticks where it decides to stay quiet.
    case 'request':
      return 'tick';
    case 'stop':
    case 'final':
      return 'ended';
    case 'tool_result':
      return CONTEXT_TOOLS.has(frame.name) ? 'context' : 'bookkeeping';
    // A skip arrived as THREE frames -- tool_call(sidecar_skip), skip,
    // tool_result -- so an insight plausibly announces itself as a tool_call
    // too. No real insight frame has ever been captured, so rather than bet on
    // one shape, accept both and let addInsight() drop the duplicate if the
    // platform sends both for the same emission.
    case 'tool_call':
      return frame.name === 'insight' ? 'insight' : 'bookkeeping';
    // Turn boundaries carry no text the rep needs; accounted for so they
    // cannot be mistaken for a gap.
    case 'start':
    case 'turn':
      return 'bookkeeping';
    case 'competitor_alert':
      return 'alert';
    case 'competitor_alert_position':
      return 'alert_position';
    default:
      // Utterances can arrive under envelope keys the type map does not
      // list, so match on shape as well as name.
      if (frame.role && frame.content) return 'utterance';
      return 'unknown';
  }
}

// The rep's line, wherever the frame happens to carry it. A tool_call puts its
// payload in `args` (a JSON *string* on the wire, as captured), while a plain
// insight frame carries `content`. Returns '' rather than throwing on anything
// unparseable -- addInsight ignores empty, so a malformed frame costs one
// talking point, not the panel.
function insightText(frame) {
  if (!frame) return '';
  if (typeof frame.content === 'string' && frame.content) return frame.content;
  var args = frame.args;
  if (typeof args === 'string') {
    try { args = JSON.parse(args); } catch (e) { return args; }
  }
  if (args && typeof args === 'object') {
    return args.content || args.insight || args.text || '';
  }
  return '';
}

window.SHOWCASE_DEMOS = window.SHOWCASE_DEMOS || {};
window.SHOWCASE_DEMOS["sidecar"] = {
  init(mount) {
    const $ = (id) => mount.querySelector('#' + id);
    const coachHero = $('coach-hero');
    const coachHeroText = coachHero ? coachHero.querySelector('.coach-hero-text') : null;
    const coachLog = $('coach-log');
    const transcript = $('sidecar-transcript');
    const context = $('sidecar-context');
    const alertsEl = $('competitor-alerts');
    const orbStage = $('orb-stage');
    const orb = orbStage ? new window.CallOrb(orbStage) : null;

    // Single-tenant demo scale: the SSE stream broadcasts every subscriber's
    // frames to every subscriber (see routes/sidecar_api.py::broadcast_event).
    // ShowcaseCall/roomSession don't cleanly expose the platform call_id on
    // this leg, so there is no reliable id to filter on yet -- render every
    // frame. If a call_id ever becomes available here, gate rendering on it.
    const activeCallId = null;

    const insights = [];
    // Turns the coach read and chose not to speak on. Shown as a count, because
    // the discretion is the product story -- a copilot that talks on every turn
    // is noise -- and because it is the only proof a quiet panel is a working
    // one.
    let passedOver = 0;

    const coachState = mount.querySelector('#coach-state');
    const coachStateText = coachState
      ? coachState.querySelector('.coach-state-text') : null;
    const coachPassed = $('coach-passed');
    const coachSummary = $('coach-summary');

    // 'Coach says' is a label for words the coach actually said, so it is only
    // honest once there are some. Before that the eyebrow reports the state.
    const STATE_LABELS = {
      idle: 'Coach says',
      listening: 'Listening',
      speaking: 'Coach says',
      ended: 'Call ended',
    };

    let currentState = 'idle';

    function setCoachState(next) {
      currentState = next;
      if (!coachState) return;
      coachState.dataset.state = next;
      if (coachStateText) coachStateText.textContent = STATE_LABELS[next] || '';
      renderLog();
    }

    // One beat per `request` frame. Re-adding the class after a forced reflow
    // restarts the animation when ticks arrive back to back.
    function beat() {
      if (!coachState) return;
      coachState.classList.remove('is-beating');
      void coachState.offsetWidth;
      coachState.classList.add('is-beating');
    }

    // Idempotent: whichever signal lands first wins, and the second is a
    // no-op. Driving this off the call state ALONE left the hero reading
    // "Connect the call..." whenever coach frames arrived without one -- a
    // page opened mid-call, or a missed state event -- which is the same
    // dead-looking panel by another route.
    function enterListening() {
      if (insights.length) return;
      if (coachHero) coachHero.classList.add('is-waiting');
      setHeroText('Listening for something worth flagging.', false);
      setCoachState('listening');
    }

    function renderPassedOver() {
      if (!coachPassed) return;
      coachPassed.textContent = passedOver
        ? `Passed over ${passedOver} turn${passedOver === 1 ? '' : 's'}`
        : '';
    }

    function renderSummary(text) {
      if (!coachSummary || !text) return;
      coachSummary.textContent = '';
      const label = document.createElement('span');
      label.className = 'eyebrow';
      label.textContent = 'Call summary';
      const body = document.createElement('p');
      body.className = 'coach-summary-text';
      body.textContent = text;
      coachSummary.appendChild(label);
      coachSummary.appendChild(body);
      coachSummary.hidden = false;
    }

    function flashHero() {
      if (!coachHero) return;
      coachHero.classList.remove('coach-flash');
      // Force reflow so re-adding the class restarts the animation even
      // when insights arrive back to back.
      void coachHero.offsetWidth;
      coachHero.classList.add('coach-flash');
    }

    // The flash is the arrival signal for a NEW talking point, so it stays
    // reserved for one. Status text swapping in must not spend it.
    function setHeroText(text, flash = true) {
      if (coachHeroText) coachHeroText.textContent = text;
      if (flash) flashHero();
    }

    // insights[0] is whatever the hero is currently showing, so the log renders
    // from index 1. Rendering the whole array put the same sentence on screen
    // twice, in two adjacent panels, every time an insight arrived.
    function renderLog() {
      if (!coachLog) return;
      const earlier = insights.slice(1);
      coachLog.textContent = '';
      if (!earlier.length) {
        // Once the call is up the hero already says the coach is listening for
        // something to flag, and "Passed over N turns" below reports what it
        // has done about it. Repeating the promise here would be the third
        // wording of one idea on one screen.
        if (!insights.length && currentState !== 'idle') return;
        const empty = document.createElement('p');
        empty.className = 'bobbys-empty';
        empty.textContent = insights.length
          ? 'Earlier talking points will collect here.'
          : 'Talking points appear here as the coach flags them.';
        coachLog.appendChild(empty);
        return;
      }
      earlier.forEach((text) => {
        const card = document.createElement('div');
        card.className = 'coach-log-item';
        card.textContent = text;
        coachLog.appendChild(card);
      });
    }

    // The turn card (routes/sidecar_api.py::_fast_pass) carries a turn_id.
    // A second frame for the SAME turn sharpens the card on screen in place:
    // one buyer turn is one card, never a new card plus an "Earlier" entry.
    let heroTurnId = null;

    function addInsight(text, turnId) {
      if (!text) return;
      if (turnId && turnId === heroTurnId && insights.length) {
        if (insights[0] === text) return;
        insights[0] = text;
        setHeroText(text);
        renderLog();
        return;
      }
      heroTurnId = turnId || null;
      // One emission can reach us twice (a tool_call announcing it and the
      // insight frame itself). Showing the same line in the hero and again
      // under "Earlier" is the exact duplication renderLog() exists to avoid.
      if (insights[0] === text) return;
      insights.unshift(text);
      if (insights.length > 8) insights.length = 8;
      setHeroText(text);
      // The hero now holds the coach's own words, so it stops being a status
      // line and goes back to being a quote.
      if (coachHero) coachHero.classList.remove('is-waiting');
      setCoachState('speaking');
      renderLog();
    }

    // Competitor alerts: a name matched mid-sentence, before the coach knows
    // how the sentence ends. `alertKey` scopes an update to the specific
    // mention it belongs to (name + timestamp), since the same competitor can
    // come up more than once on a call.
    function alertKey(frame) { return frame.name + '@' + String(frame.at); }

    // "1 more word to come" reads as a typo once it's plural everywhere else,
    // and the countdown does land on exactly 1. Shared by addAlert and
    // positionAlert so the two can never drift into different wording for
    // the same number.
    function wordsLabel(n) {
      return n + (n === 1 ? ' more word to come' : ' more words to come');
    }

    // Looked up by the exact per-mention key (name + timestamp), never by
    // name alone: a dropped or out-of-order frame for a second mention of the
    // same competitor must no-op rather than silently overwrite the wrong
    // row's countdown. Walking `children` also means nothing from the wire
    // is ever interpolated into a CSS selector, so there is no escaping to
    // get right.
    function findAlertRow(key) {
      if (!alertsEl) return null;
      for (const child of alertsEl.children) {
        if (child.dataset && child.dataset.alertKey === key) return child;
      }
      return null;
    }

    function addAlert(frame) {
      if (!alertsEl || !frame || !frame.name) return;
      const empty = alertsEl.querySelector('.bobbys-empty');
      if (empty) empty.remove();
      const key = alertKey(frame);
      // Upsert, not append. The coach's flag_competitor tool re-broadcasts
      // an alert the text detector already reported, with `sources` grown
      // to ["local", "swaig"]. That frame carries the ORIGINAL alert's
      // `at`, so its key matches the row already on screen: refresh the
      // chips in place rather than prepend a second row for one mention.
      const existing = findAlertRow(key);
      // A position frame may already have landed on this row, and a merge
      // frame carries words_to_come: null; keep the countdown it set
      // instead of winding the row back to "still talking".
      const prevPos = existing ? existing.querySelector('.alert-pos') : null;
      const prevPosText = prevPos ? prevPos.textContent : '';
      const row = existing || document.createElement('div');
      row.className = 'alert-row';
      // `data-alert-name` is informational (styling/QA hooks) only --
      // positionAlert() never matches on it, only on the exact alert key.
      row.dataset.alertName = frame.name;
      row.dataset.alertKey = key;
      const name = document.createElement('strong');
      name.textContent = frame.name;
      const quote = document.createElement('span');
      quote.className = 'alert-quote';
      quote.textContent = '“' + (frame.matched || frame.name) + '”'
        + (frame.leg ? ' · ' + frame.leg : '');
      const chips = document.createElement('span');
      chips.className = 'alert-sources';
      for (const s of (frame.sources || [])) {
        const c = document.createElement('i');
        c.className = 'alert-chip alert-chip-' + s;
        c.textContent = s === 'swaig' ? 'coach' : 'detector';
        chips.append(c);
      }
      const pos = document.createElement('span');
      pos.className = 'alert-pos';
      pos.textContent = (frame.words_to_come == null)
        ? (prevPosText || 'still talking…')
        : wordsLabel(frame.words_to_come);
      row.textContent = '';
      row.append(name, quote, chips, pos);
      if (!existing) alertsEl.prepend(row);
    }

    function positionAlert(frame) {
      if (!alertsEl || !frame) return;
      const row = findAlertRow(alertKey(frame));
      if (!row) return;
      const pos = row.querySelector('.alert-pos');
      if (pos) pos.textContent = wordsLabel(frame.words_to_come);
    }

    // Role → lane mapping. The source demo's tested topology (sidecar_app.py
    // :298-304, confirmed in Task 1) has the rep answer as the sidecar's
    // "remote-caller" leg while `connect` dials the AI buyer out as the
    // "local-caller" leg (customer_role = "local-caller"). Also tolerate
    // plainer role strings in case a deployment sends them instead.
    // TODO: pin this against a live call once ai_sidecar utterance frames
    // can be observed on a real space -- role strings here are read from
    // the source, not yet packet-verified for this exact showcase build.
    function laneFor(role) {
      const r = (role || '').toLowerCase();
      if (r === 'local-caller' || r === 'customer' || r === 'caller') {
        return { cls: 'agent', label: 'Customer' };
      }
      if (r === 'remote-caller' || r === 'agent' || r === 'rep' || r === 'user') {
        return { cls: 'user', label: 'You' };
      }
      // Unknown role: default to the Customer lane but keep the raw role
      // string visible as the lane label so it's obvious this is a guess.
      return { cls: 'agent', label: role || 'Customer' };
    }

    function addBubble(role, content) {
      if (!content || !transcript) return;
      const empty = transcript.querySelector('.bobbys-empty');
      if (empty) empty.remove();
      const lane = laneFor(role);
      const bubble = document.createElement('div');
      bubble.className = `replay-bubble ${lane.cls}`;
      const who = document.createElement('div');
      who.className = 'replay-who';
      who.textContent = lane.label;
      const p = document.createElement('p');
      p.textContent = content;
      bubble.appendChild(who);
      bubble.appendChild(p);
      transcript.appendChild(bubble);
      transcript.scrollTop = transcript.scrollHeight;
    }

    // Best-effort context card: the trimmed SSE frame's `args` field only
    // carries structured data when the platform attaches the tool_call's
    // arguments to its paired tool_result (not guaranteed); `content` is the
    // tool's spoken-prose response either way, so that's always shown as a
    // fallback field. Live verification should confirm the exact shape.
    function addContextCard(name, args, content) {
      if (!context) return;
      const empty = context.querySelector('.bobbys-empty');
      if (empty) empty.remove();
      const card = document.createElement('div');
      card.className = 'bobbys-reservation-card sidecar-context-card';
      const title = document.createElement('div');
      title.className = 'bobbys-reservation-name';
      title.textContent = name;
      card.appendChild(title);

      const fields = document.createElement('div');
      fields.className = 'bobbys-reservation-party';
      const entries = args && typeof args === 'object' ? Object.entries(args).slice(0, 3) : [];
      if (entries.length) {
        fields.textContent = entries.map(([k, v]) => `${k}: ${v}`).join(' · ');
      } else if (content) {
        fields.textContent = String(content).slice(0, 160);
      }
      card.appendChild(fields);

      context.insertBefore(card, context.firstChild);
    }

    function handleFrame(frame) {
      if (!frame || typeof frame.type !== 'string') return;
      if (activeCallId && frame.call_id && frame.call_id !== activeCallId) return;
      switch (frameKind(frame)) {
        case 'insight':
          addInsight(insightText(frame), frame.turn_id);
          break;
        case 'utterance':
          addBubble(frame.role, frame.content);
          break;
        case 'context':
          addContextCard(frame.name, frame.args, frame.content);
          break;
        case 'tick':
          // The coach read a turn. Say so, even when it says nothing.
          beat();
          enterListening();
          break;
        case 'skip':
          passedOver += 1;
          renderPassedOver();
          enterListening();
          break;
        case 'summary':
          renderSummary(frame.content);
          break;
        case 'alert':
          addAlert(frame);
          break;
        case 'alert_position':
          positionAlert(frame);
          break;
        case 'ended':
          setCoachState('ended');
          break;
        default:
          break; // bookkeeping + unknown: accounted for, nothing to draw
      }
    }

    let stream = null;

    function openStream() {
      if (stream) return;
      stream = new EventSource('/api/sidecar/stream');
      stream.onmessage = (ev) => {
        let frame;
        try { frame = JSON.parse(ev.data); }
        catch (e) { return; } // heartbeat/comment lines never reach onmessage
        handleFrame(frame);
      };
    }

    openStream();

    const call = new ShowcaseCall({
      experience: 'sidecar',
      videoContainer: $('video-container'),
      connectBtn: $('connect-btn'),
      disconnectBtn: $('disconnect-btn'),
      statusEl: $('status'),
      video: false,
      placeholderHtml: '',
      connectedText: 'Connected. Try the renewal line and watch the coach.',
      onStateChange(state) {
        // The panel has to react to the CALL, not only to coach frames: the
        // coach's first `request` can be seconds behind the connect, and until
        // something moves the panel still reads "Connect the call...", which is
        // the sentence that made a live call look like a dead one.
        if (state === 'live') {
          enterListening();
        } else if (state === 'idle' || state === 'ended') {
          setCoachState('ended');
        }
        if (!orb) return;
        orb.setState(state);
        if (state === 'live' && call.roomSession) {
          orb.attachMedia(call.roomSession.remoteStream, call.roomSession.localStream);
        }
      },
    });

    if (orb) {
      orb.bind({ onCall: call.connect, onHangup: call.disconnect });
      call.bindOrb(orb);
    }

    return {
      destroy() {
        try { call.destroy(); } catch (e) { /* down */ }
        if (orb) orb.detach();
        if (stream) { stream.close(); stream = null; }
      },
    };
  },
};
