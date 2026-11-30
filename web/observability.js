// Renders the post-call observability viewer from /api/calls/latest.
// Dependency-free: metric tiles, transcript timeline, optional recording player.
function renderObservability(root, call) {
  const obs = (call && call.observability) || {};
  const metrics = root.querySelector('#obs-metrics');
  const tiles = [
    ['Duration', obs.duration_seconds != null ? obs.duration_seconds + 's' : '—'],
    ['Turns', obs.turn_count != null ? obs.turn_count : '—'],
    ['AI actions', obs.swaig_count != null ? obs.swaig_count : '—'],
  ];
  metrics.replaceChildren(...tiles.map(([label, val]) => {
    const tile = document.createElement('div');
    tile.className = 'obs-tile';
    const v = document.createElement('span');
    v.className = 'obs-tile-val';
    v.textContent = String(val);
    const l = document.createElement('span');
    l.className = 'obs-tile-label';
    l.textContent = label;
    tile.append(v, l);
    return tile;
  }));

  root.querySelector('#obs-summary').textContent = (call && call.summary) || '';

  const rec = root.querySelector('#obs-recording');
  if (obs.recording_url) {
    const label = document.createElement('span');
    label.className = 'eyebrow';
    label.textContent = 'Recording';
    const audio = document.createElement('audio');
    audio.controls = true;
    audio.preload = 'none';
    audio.src = obs.recording_url;
    rec.replaceChildren(label, audio);
  } else {
    rec.replaceChildren();
  }

  const tl = root.querySelector('#obs-timeline');
  tl.innerHTML = '';
  (obs.turns || []).forEach(t => {
    const li = document.createElement('li');
    li.className = 'obs-turn ' + (t.role === 'user' ? 'user' : 'agent');
    const who = document.createElement('span');
    who.className = 'obs-who';
    who.textContent = t.role === 'user' ? 'Visitor' : 'Sigmond';
    const txt = document.createElement('span');
    txt.className = 'obs-text';
    txt.textContent = t.text;
    li.append(who, txt);
    tl.append(li);
  });
  if (!(obs.turns || []).length) {
    tl.innerHTML = '<li class="obs-turn agent"><span class="obs-text">' +
      'Transcript will appear here after the webhook arrives.</span></li>';
  }

  const json = root.querySelector('#captured-json');
  if (json) json.textContent =
    JSON.stringify((call && call.post_prompt_data) || {}, null, 2);
}
window.renderObservability = renderObservability;
