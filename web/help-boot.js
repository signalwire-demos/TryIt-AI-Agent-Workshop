// Mounts the Workshop help card on /staging. Deferred: runs after the page's inline scripts,
// so STEPS_META, state, setActiveStep and _voiceOrb already exist.
(function () {
  'use strict';
  if (!window.HelpPanel || !window.HelpCall || typeof STEPS_META === 'undefined') return;

  function slugOf(route) { return String(route || '').replace(/^\//, ''); }
  function metaOf(route) { return STEPS_META.filter(function (s) { return s.route === route; })[0] || {}; }
  function chipsOf(route) { return metaOf(route).prompts || []; }
  function peekOf(route) { return metaOf(route).helpPeek || null; }
  function currentRoute() {
    try { if (state && state.activeStep) return state.activeStep; } catch (e) { /* not defined */ }
    return STEPS_META[0].route;
  }

  var route = currentRoute();
  var helpMode = null;   // "audio" | "video" while a help call is connecting or live
  var helpState = 'idle';

  var root = document.createElement('div');
  root.id = 'help-root';
  document.body.appendChild(root);

  var help = window.HelpPanel.mount(root, {
    step: slugOf(route),
    chips: chipsOf(route),
    peek: peekOf(route),
    onVoice: function () { toggle('audio'); },
    onVideo: function () { toggle('video'); }
  });

  function toggle(mode) {
    if (helpMode === mode && helpState !== 'idle') { window.HelpCall.end(); return; }
    help.notice('');
    window.HelpCall.start({
      mode: mode,
      step: slugOf(currentRoute()),
      rootElement: help.callArea,
      onState: function (name, msg) {
        if (name === 'starting') { helpMode = mode; helpState = 'connecting'; }
        else if (name === 'in-call') { helpState = 'live'; }
        else { helpMode = null; helpState = 'idle'; }
        help.setCallState(helpState, mode);
        if (name === 'error' && mode === 'audio' && msg) help.notice(String(msg));
        syncOrbs();
      }
    });
  }

  // One call at a time across the page's orb and the help card.
  function orbBusy() {
    try { if (_voiceOrb && _voiceOrb.state !== 'idle') return true; } catch (e) { /* not defined */ }
    return !!document.querySelector('.voice-orb.is-connecting, .voice-orb.is-live');
  }
  function syncOrbs() {
    var calling = helpState !== 'idle';
    Array.prototype.forEach.call(document.querySelectorAll('.voice-orb'), function (b) {
      if (calling) { if (!b.disabled) { b.disabled = true; b.dataset.helpOff = '1'; } }
      else if (b.dataset.helpOff) { b.disabled = false; delete b.dataset.helpOff; }
    });
    help.setBlocked(!calling && orbBusy());
  }
  setInterval(syncOrbs, 400);
  // The page re-renders its orbs on every version switch; block a click on a fresh orb
  // before the next sync so a second call can never start during a help call.
  document.addEventListener('click', function (e) {
    if (helpState !== 'idle' && e.target.closest && e.target.closest('.voice-orb')) {
      e.preventDefault(); e.stopImmediatePropagation();
    }
  }, true);

  var orig = window.setActiveStep;
  if (typeof orig === 'function') {
    window.setActiveStep = function (r) {
      var out = orig.apply(this, arguments);
      help.setStep(slugOf(r), chipsOf(r), peekOf(r));
      syncOrbs();
      return out;
    };
  }
})();
