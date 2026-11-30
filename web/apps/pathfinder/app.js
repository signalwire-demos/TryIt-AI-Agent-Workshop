/* Pathfinder spectator page.

   There is no WebRTC client here on purpose: a run is two agents on one
   on-net call, so this page watches the server's run log instead of joining.
   That is why it polls rather than subscribing to user_event frames the way
   every other hosted app does.
*/
(function () {
  'use strict';

  var POLL_MS = 1200;
  var POLL_CEILING = 260;   // ~5.2 min at POLL_MS, past the 300s server call cap

  var el = {
    pick: document.getElementById('tree-pick'),
    loading: document.getElementById('tree-loading'),
    run: document.getElementById('run'),
    note: document.getElementById('note'),
    goalPanel: document.getElementById('goal-panel'),
    goalLabel: document.getElementById('goal-label'),
    budgetPresses: document.getElementById('budget-presses'),
    budgetDepth: document.getElementById('budget-depth'),
    nodes: document.getElementById('nodes'),
    empty: document.getElementById('empty'),
    chip: document.getElementById('outcome-chip'),
    silence: document.getElementById('silence-text')
  };

  var trees = [];
  var selected = '';
  var polling = null;
  var maxPresses = null;

  /* ---------- setup ---------- */

  function loadTrees() {
    fetch('/api/pathfinder/trees')
      .then(function (r) { return r.json(); })
      .then(function (body) {
        trees = body.trees || [];
        selected = body.default || (trees[0] && trees[0].key) || '';
        renderPicker();
        el.run.disabled = !selected;
        var resume = new URLSearchParams(location.search).get('run');
        if (resume) attach(resume);
      })
      .catch(function () {
        el.loading.textContent = 'Could not load the phone trees.';
      });
  }

  function renderPicker() {
    el.pick.innerHTML = '';
    trees.forEach(function (t) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'tree';
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', String(t.key === selected));
      b.innerHTML = '<span class="tree-name"></span>' +
                    '<span class="tree-meta"></span>';
      b.querySelector('.tree-name').textContent = t.label;
      b.querySelector('.tree-meta').textContent =
        'goal: ' + t.goal + ' · ' + t.nodes + ' nodes';
      b.addEventListener('click', function () {
        selected = t.key;
        renderPicker();
      });
      el.pick.appendChild(b);
    });
  }

  /* ---------- starting a run ---------- */

  el.run.addEventListener('click', function () {
    if (!selected) return;
    el.run.disabled = true;
    el.run.textContent = 'Dialing…';
    setNote('');
    reset();

    fetch('/api/pathfinder/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tree: selected })
    })
      .then(function (r) {
        return r.json().then(function (body) { return { status: r.status, body: body }; });
      })
      .then(function (res) {
        if (res.status === 200) return begin(res.body);
        failed(explain(res.status, res.body));
      })
      .catch(function () { failed('The run could not be started.'); });
  });

  function explain(status, body) {
    var detail = body && body.detail;
    if (status === 403 && detail && detail.needs_connected) {
      return 'Runs are not available on this deployment right now. Connect ' +
             'a SignalWire Space to run it on your own Space.';
    }
    if (status === 429) {
      if (typeof detail === 'string') return detail;
      return (detail && detail.detail) || 'Run limit reached. Try again later.';
    }
    if (typeof detail === 'string') return detail;
    return 'The run could not be started.';
  }

  function failed(message) {
    setNote(message, true);
    el.run.disabled = false;
    el.run.textContent = 'Start the run';
    chip('', '');
  }

  function setNote(text, isError) {
    el.note.textContent = text || '';
    el.note.classList.toggle('error', !!isError);
    el.note.hidden = !text;
  }

  /* Attach to a run already in flight (or finished), so reloading the page
     mid-run does not lose it and a run can be linked to. */
  function attach(jobId) {
    fetch('/api/pathfinder/run/' + encodeURIComponent(jobId))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (state) {
        if (!state) return;
        el.run.textContent = 'Run it again';
        begin({ job_id: jobId, tree: state.tree, goal: state.goal });
      })
      .catch(function () {});
  }

  function begin(run) {
    el.goalLabel.textContent = run.goal;
    var tree = trees.filter(function (t) { return t.key === run.tree; })[0];
    maxPresses = ((tree && tree.limits) || {}).max_presses;
    el.budgetPresses.textContent = '0 of ' + (maxPresses != null ? maxPresses : '—');
    var depth = ((tree && tree.limits) || {}).max_depth;
    el.budgetDepth.textContent = depth != null ? depth : '—';
    el.goalPanel.hidden = false;
    el.empty.hidden = true;
    el.silence.textContent = 'Nothing. The call is running.';
    chip('Navigating ' + (tree ? tree.label : run.tree), 'running');
    poll(run.job_id, 0, 0);
  }

  /* ---------- watching ---------- */

  function poll(jobId, since, ticks) {
    clearTimeout(polling);
    fetch('/api/pathfinder/run/' + encodeURIComponent(jobId) + '?since=' + since)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (state) {
        if (!state) return failed('Lost track of that run.');
        (state.events || []).forEach(append);
        if (state.done) return finish(state.outcome);
        if (ticks >= POLL_CEILING) return finish('');
        polling = setTimeout(function () {
          poll(jobId, state.next_index, ticks + 1);
        }, POLL_MS);
      })
      .catch(function () {
        // A dropped poll is not a failed run; try again on the next tick.
        polling = setTimeout(function () { poll(jobId, since, ticks + 1); }, POLL_MS);
      });
  }

  var HEARD_LABEL = {
    ivr_wait: 'Heard, still playing',
    menu_complete: 'Menu finished listing',
    press_digit: 'Single instruction',
    select_option: 'Option chosen',
    answer_verbally: 'Spoken answer required',
    provide_field: 'Caller data requested',
    human_answered: 'A human answered',
    voicemail_detected: 'Voicemail',
    dead_end: 'No path forward'
  };

  function append(ev) {
    var li = document.createElement('li');
    li.className = 'node node-enter';
    if (ev.kind === 'human_answered') li.classList.add('terminal');
    if (ev.kind === 'dead_end' || ev.kind === 'voicemail_detected') li.classList.add('dead');

    var heard = document.createElement('p');
    heard.className = 'heard';
    var kind = document.createElement('span');
    kind.className = 'heard-kind';
    kind.textContent = HEARD_LABEL[ev.kind] || ev.kind;
    heard.appendChild(kind);
    // The option list below already states what was heard on a menu turn;
    // repeating a count above it would be the same fact twice.
    var text = heardText(ev);
    if (text) heard.appendChild(document.createTextNode(text));
    li.appendChild(heard);

    var options = (ev.options && ev.options.length) ? ev.options
                : (ev.args && ev.args.heard_options) || [];
    if (options.length) li.appendChild(optionList(options, ev.pressed));
    if (ev.digits) li.appendChild(pressRow(ev));

    if (ev.presses != null) {
      el.budgetPresses.textContent =
        ev.presses + ' of ' + (maxPresses != null ? maxPresses : '—');
    }
    el.nodes.appendChild(li);
  }

  function heardText(ev) {
    var a = ev.args || {};
    return a.heard || a.greeting || a.instruction_heard || a.question_heard ||
           a.request_heard || a.reason || '';
  }

  function optionList(options, pressed) {
    var ul = document.createElement('ul');
    ul.className = 'options';
    options.forEach(function (opt) {
      var text = String(opt);
      var split = text.indexOf(':');
      var digit = split > -1 ? text.slice(0, split) : '';
      var label = split > -1 ? text.slice(split + 1) : text;
      var li = document.createElement('li');
      if (digit && digit === pressed) li.className = 'taken';
      var d = document.createElement('span');
      d.className = 'd';
      d.textContent = digit ? digit + ' → ' : '';
      li.appendChild(d);
      li.appendChild(document.createTextNode(label));
      ul.appendChild(li);
    });
    return ul;
  }

  function pressRow(ev) {
    var row = document.createElement('div');
    row.className = 'press';
    var digit = document.createElement('span');
    digit.className = 'press-digit';
    digit.textContent = ev.digits;
    var why = document.createElement('span');
    why.className = 'press-why';
    // The reason code is the scorer's own, not a label invented here.
    why.innerHTML = 'chosen by code · <b></b>';
    why.querySelector('b').textContent = ev.why || 'scored';
    row.appendChild(digit);
    row.appendChild(why);
    return row;
  }

  function finish(outcome) {
    clearTimeout(polling);
    el.run.disabled = false;
    el.run.textContent = 'Run it again';
    el.silence.textContent = 'Nothing. Not once, for the whole call.';
    if (outcome === 'human_answered') chip('Reached a human', 'human');
    else if (outcome === 'voicemail_detected') chip('Hit voicemail', 'dead');
    else if (outcome === 'dead_end') chip('Dead end', 'dead');
    else chip('Run ended', 'dead');
  }

  function chip(text, kind) {
    el.chip.textContent = text;
    el.chip.className = 'chip' + (kind ? ' ' + kind : '');
    el.chip.hidden = !text;
  }

  function reset() {
    clearTimeout(polling);
    el.nodes.innerHTML = '';
    el.empty.hidden = false;
    chip('', '');
  }

  loadTrees();
})();
