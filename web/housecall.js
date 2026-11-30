// HouseCall (signalwire-demos/housecall): Trenton, the real estate agent.
// Same ShowcaseCall wiring as web/assistant_live.js, voice-only. Upstream's
// own page is an admin dashboard that lists every caller's lead; that is not
// public-safe, so the showcase shows this call page and logs Trenton's tool
// calls as they happen instead.
window.SHOWCASE_DEMOS = window.SHOWCASE_DEMOS || {};
window.SHOWCASE_DEMOS["housecall"] = {
  init(mount) {
    const $ = (id) => mount.querySelector('#' + id);
    const log = $('housecall-log');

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
      experience: 'housecall',
      videoContainer: $('video-container'),
      connectBtn: $('connect-btn'),
      disconnectBtn: $('disconnect-btn'),
      statusEl: $('status'),
      video: false,
      placeholderHtml: '',
      connectedText: 'Connected. Trenton will greet you.',
      onEvent: appendActivity,
    });

    return {
      destroy() {
        try { call.destroy(); } catch (e) { /* already down */ }
      },
    };
  },
};
