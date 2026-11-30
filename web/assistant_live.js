// The shared assistant_live agent's own standalone page. Same
// ShowcaseCall wiring pattern as web/concierge.js, voice-only (no video).
// experiences/assistant/app.js and experiences/veronica/app.js reuse this
// exact pattern (constructing their own ShowcaseCall keyed to
// "assistant_live") for the click-to-call button on those pages.
window.SHOWCASE_DEMOS = window.SHOWCASE_DEMOS || {};
window.SHOWCASE_DEMOS["assistant_live"] = {
  init(mount) {
    const $ = (id) => mount.querySelector('#' + id);
    const log = $('assistant-live-log');

    function appendActivity(e) {
      if (!log || e.type !== 'tool_activity') return;
      const empty = log.querySelector('.bobbys-empty');
      if (empty) empty.remove();
      const li = document.createElement('li');
      const strong = document.createElement('strong');
      strong.textContent = (e.name || 'tool').replaceAll('_', ' ') + ': ';
      li.append(strong, document.createTextNode(e.result || ''));
      log.prepend(li);
    }

    const call = new ShowcaseCall({
      experience: 'assistant_live',
      videoContainer: $('video-container'),
      connectBtn: $('connect-btn'),
      disconnectBtn: $('disconnect-btn'),
      statusEl: $('status'),
      video: false,
      placeholderHtml: '',
      connectedText: 'Connected. Say hello.',
      onEvent: appendActivity,
    });

    return {
      destroy() {
        try { call.destroy(); } catch (e) { /* already down */ }
      },
    };
  },
};
