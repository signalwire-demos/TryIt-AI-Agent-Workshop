// Penny (signalwire-python tutorial/full-guardrails-agent): The Copper Pot's
// host. Same ShowcaseCall wiring as web/housecall.js, voice-only. The log
// shows each tool's checked result, so a visitor can see that the book, not
// the model, decided what happened.
window.SHOWCASE_DEMOS = window.SHOWCASE_DEMOS || {};
window.SHOWCASE_DEMOS["penny"] = {
  init(mount) {
    const $ = (id) => mount.querySelector('#' + id);
    const log = $('penny-log');

    function appendActivity(e) {
      if (!log || e.type !== 'tool_activity' || e.name === 'hangup_hook') return;
      const empty = log.querySelector('.bobbys-empty');
      if (empty) empty.remove();
      const li = document.createElement('li');
      const strong = document.createElement('strong');
      strong.textContent = (e.name || 'tool').replaceAll('_', ' ') + ': ';
      li.append(strong, document.createTextNode(e.result || ''));
      log.prepend(li);
    }

    const call = new ShowcaseCall({
      experience: 'penny',
      videoContainer: $('video-container'),
      connectBtn: $('connect-btn'),
      disconnectBtn: $('disconnect-btn'),
      statusEl: $('status'),
      video: false,
      placeholderHtml: '',
      connectedText: 'Connected. Penny will greet you.',
      onEvent: appendActivity,
    });

    return {
      destroy() {
        try { call.destroy(); } catch (e) { /* already down */ }
      },
    };
  },
};
