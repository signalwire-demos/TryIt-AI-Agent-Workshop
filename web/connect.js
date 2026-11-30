// Connect-your-space modal + the needs_connected fetch contract.
// Task 9 (and any future provisioning UI) relies on window.showcaseConnect
// and provisionFetch staying stable, so keep this the single source of
// truth for "is the visitor's SignalWire space connected right now".
(function () {
  var modal = document.getElementById('connect-modal');
  var form = document.getElementById('connect-form');
  var openBtn = document.getElementById('connect-open');
  var cancelBtn = document.getElementById('connect-cancel');
  var errorEl = document.getElementById('connect-error');
  var statusEl = document.getElementById('connect-status');
  var spaceInput = document.getElementById('connect-space');
  var projectInput = document.getElementById('connect-project-id');
  var tokenInput = document.getElementById('connect-token');
  var blockInput = document.getElementById('connect-block');

  // ---- Paste the Dashboard's env block ----
  //
  // JS twin of swx/creds.py parse_env_block, with the same mapping rules, so
  // a visitor who pastes into the textarea sees the same fields fill that the
  // server would have derived from the same text.
  //
  // signalwire/docs issue #679: tokens are opaque strings. Nothing here reads
  // a value to decide what it is; the KEY decides, and the value is handed
  // through untouched apart from surrounding whitespace and one matching pair
  // of quotes. That also keeps the Project ID free of a UUID assumption.
  var EXACT_CRED_KEYS = {
    SIGNALWIRE_SPACE: 'space',
    SIGNALWIRE_PROJECT_ID: 'project_id',
    SIGNALWIRE_API_TOKEN: 'token'
  };
  // `KEY`, `export KEY`, `set KEY` (Windows), with `=` or `:`. The NAME shape
  // is checked, never the value, so a bare pasted token (no key in front of
  // it) is ignored rather than guessed at.
  var CRED_LINE_RE = /^(?:export\s+|set\s+)?([A-Za-z_][A-Za-z0-9_.\-]*)\s*[=:]\s*([\s\S]*)$/i;

  function credFieldForKey(key) {
    var name = String(key || '').trim().toUpperCase();
    if (Object.prototype.hasOwnProperty.call(EXACT_CRED_KEYS, name)) {
      return { field: EXACT_CRED_KEYS[name], exact: true };
    }
    // PROJECT is tested before SPACE/HOST/URL so a name carrying both
    // (PROJECT_URL) lands on the project and never pollutes the Space field.
    if (name.indexOf('PROJECT') !== -1) return { field: 'project_id', exact: false };
    if (name.indexOf('TOKEN') !== -1 || name.indexOf('API_KEY') !== -1 ||
        name.indexOf('APIKEY') !== -1) return { field: 'token', exact: false };
    if (name.indexOf('SPACE') !== -1 || name.indexOf('HOST') !== -1 ||
        name.indexOf('URL') !== -1) return { field: 'space', exact: false };
    return null;
  }

  function unwrapCredValue(value) {
    var out = String(value == null ? '' : value).trim();
    var first = out.charAt(0);
    if (out.length >= 2 && first === out.charAt(out.length - 1) &&
        (first === '"' || first === "'")) {
      out = out.slice(1, -1);
    }
    return out;
  }

  // Returns only the fields it recognised: {space?, project_id?, token?}.
  // Never throws on junk.
  function parseCredBlock(text) {
    var raw = String(text == null ? '' : text).replace(/^﻿/, '');
    var found = {};
    var exact = {};
    function take(key, value) {
      var mapped = credFieldForKey(key);
      if (!mapped) return;
      var v = unwrapCredValue(value);
      if (!v) return;
      // An exact Dashboard name overrides an earlier by-meaning guess;
      // otherwise the first occurrence stands.
      if (Object.prototype.hasOwnProperty.call(found, mapped.field) &&
          !(mapped.exact && !exact[mapped.field])) return;
      found[mapped.field] = v;
      exact[mapped.field] = mapped.exact;
    }
    var trimmed = raw.trim();
    if (trimmed.charAt(0) === '{') {
      var data = null;
      try { data = JSON.parse(trimmed); } catch (e) { data = null; }
      if (data && typeof data === 'object' && !Array.isArray(data)) {
        Object.keys(data).forEach(function (k) {
          if (typeof data[k] === 'string') take(k, data[k]);
        });
        return found;
      }
    }
    raw.split(/\r?\n/).forEach(function (line) {
      var t = line.trim();
      if (!t || t.charAt(0) === '#') return;
      var m = CRED_LINE_RE.exec(t);
      if (m) take(m[1], m[2]);
    });
    return found;
  }

  function credEl(ref) {
    if (!ref) return null;
    return typeof ref === 'string' ? document.getElementById(ref) : ref;
  }

  // Display mask for the receipt: the first 10 characters, then dots.
  //
  // This is presentation, not a check. Issue #679 forbids reading a token's
  // shape, so nothing here tests a prefix, a pattern or a length; a value
  // shorter than ten characters simply shows what it has, followed by dots.
  // The full token is never written into the page.
  function maskCredToken(token) {
    return String(token == null ? '' : token).slice(0, 10) + '••••';
  }

  // Receipt rows, in reading order. The token row is the only masked one.
  var CRED_RECEIPT_ROWS = [
    { field: 'space', label: 'Space' },
    { field: 'project_id', label: 'Project' },
    { field: 'token', label: 'Token', mask: true }
  ];
  var CRED_PARTIAL_TAIL = ' of 3 values. Fill in the rest below.';

  // The read-back that replaces the textarea once a paste yields all three
  // values. Every value here came from the visitor's clipboard or dropped
  // file, so it reaches the DOM through textContent and nothing else.
  function renderCredReceipt(rowsEl, values) {
    if (!rowsEl) return;
    rowsEl.textContent = '';
    CRED_RECEIPT_ROWS.forEach(function (row) {
      var line = document.createElement('div');
      line.className = 'cred-receipt-row';
      var check = document.createElement('span');
      check.className = 'cred-receipt-check';
      check.setAttribute('aria-hidden', 'true');
      check.textContent = '✓';
      var label = document.createElement('span');
      label.className = 'cred-receipt-label';
      label.textContent = row.label;
      var value = document.createElement('span');
      value.className = 'cred-receipt-value';
      value.textContent = row.mask ? maskCredToken(values[row.field])
                                   : String(values[row.field] || '');
      line.appendChild(check);
      line.appendChild(label);
      line.appendChild(value);
      rowsEl.appendChild(line);
    });
  }

  // The submit control on each surface (portal Connect, drawer "Connect
  // account", wizard "Save & continue") stays disabled until all three values
  // are present, whichever path filled them.
  function updateCredGate(submitEl, fields) {
    if (!submitEl) return;
    var ready = true;
    Object.keys(fields).forEach(function (name) {
      var el = credEl(fields[name]);
      if (!el || !String(el.value || '').trim()) ready = false;
    });
    submitEl.disabled = !ready;
  }

  // Wire one paste panel to the three inputs it feeds. `fields` maps
  // 'space' / 'project_id' / 'token' to an element or an element id;
  // `opts.submit` is the button to gate. Shared with the workshop drawer and
  // wizard through window.wireCredPaste so the parse, fill, receipt, partial
  // hint, is-filled highlight, gate and .env-drop behaviour is written once.
  //
  // The panel's parts are found by class inside the enclosing .cred-paste, so
  // the three surfaces stay identical by sharing markup names rather than by
  // each passing its own ids.
  function wireCredPaste(area, fields, opts) {
    if (!area || area.getAttribute('data-cred-paste') === 'on') return;
    area.setAttribute('data-cred-paste', 'on');
    opts = opts || {};
    var panel = area.closest ? area.closest('.cred-paste') : null;
    var entry = panel ? panel.querySelector('.cred-paste-entry') : null;
    var hintEl = panel ? panel.querySelector('.cred-paste-hint') : null;
    var receipt = panel ? panel.querySelector('.cred-receipt') : null;
    var rowsEl = panel ? panel.querySelector('.cred-receipt-rows') : null;
    var changeBtn = panel ? panel.querySelector('.cred-receipt-change') : null;
    var submitEl = credEl(opts.submit);
    var baseHint = hintEl ? hintEl.textContent : '';
    // Fields the visitor typed in. Explicit fields beat the block on the
    // server, so they beat it here too: a later commit re-reads the block but
    // leaves these alone. Emptying a field hands it back to the block.
    var edited = {};
    // The textarea's text at the moment "Change" was clicked. While it is
    // unchanged, a commit does not put the receipt back: "Change" means the
    // visitor asked for the textarea, and clicking away is not a retraction.
    var changedFrom = null;

    function gate() { updateCredGate(submitEl, fields); }

    function hideReceipt() {
      if (receipt) receipt.hidden = true;
      if (entry) entry.hidden = false;
      if (panel) panel.classList.remove('has-receipt');
    }

    // `commit` marks the arrivals that finish a block: a paste, a dropped
    // .env, leaving the textarea. Single keystrokes never commit, so someone
    // typing the block out by hand is not cut off mid-word by the receipt
    // taking the textarea away.
    function fill(commit) {
      var parsed = parseCredBlock(area.value);
      // Editing the textarea after "Change" retracts it; until then a commit
      // leaves the textarea where the visitor put it.
      if (changedFrom !== null && area.value !== changedFrom) changedFrom = null;
      var count = 0;
      // What the form will actually submit: the block's value for each field,
      // except where the visitor typed over it. The receipt reads this back,
      // so it can never show a value the Connect button would not send.
      var shown = {};
      Object.keys(fields).forEach(function (name) {
        var el = credEl(fields[name]);
        if (parsed[name]) count += 1;
        if (!el) {
          if (parsed[name]) shown[name] = parsed[name];
          return;
        }
        if (parsed[name] && !edited[name]) {
          el.value = parsed[name];
          el.classList.add('is-filled');
        }
        shown[name] = el.value;
      });
      if (count === 3 && commit && changedFrom === null && receipt && entry) {
        // Whole block read: swap the textarea for the masked read-back. The
        // textarea keeps its text so "Change" can bring it straight back.
        renderCredReceipt(rowsEl, shown);
        entry.hidden = true;
        receipt.hidden = false;
        if (panel) panel.classList.add('has-receipt');
        if (hintEl) hintEl.textContent = baseHint;
      } else {
        hideReceipt();
        // 1 or 2 values: say how many landed and leave the rest to the fields
        // below, which are already highlighted where the paste reached them.
        if (hintEl) {
          hintEl.textContent = count > 0 && count < 3
            ? 'Read ' + count + CRED_PARTIAL_TAIL
            : baseHint;
        }
      }
      gate();
    }

    // Back to the textarea, with what was pasted still in it, and it stays
    // there until that text is actually edited.
    if (changeBtn) changeBtn.addEventListener('click', function () {
      changedFrom = area.value;
      hideReceipt();
      area.focus();
    });

    // Typing in a field wins over the block (the server already resolves it
    // that way), so the paste highlight comes off the moment it is edited and
    // no later commit writes over what was typed. Emptying the field is not an
    // edit to defend: the block may fill it again.
    Object.keys(fields).forEach(function (name) {
      var el = credEl(fields[name]);
      if (!el || el.getAttribute('data-cred-field') === 'on') return;
      el.setAttribute('data-cred-field', 'on');
      el.addEventListener('input', function () {
        edited[name] = !!el.value;
        el.classList.remove('is-filled');
        gate();
      });
    });

    // Back to an empty panel: no pasted text, no receipt, no highlight, and
    // the submit control gated again. `keepFields` leaves the three inputs
    // alone (the portal's post-error path, which drops only the secrets).
    function reset(keepFields) {
      area.value = '';
      changedFrom = null;
      Object.keys(fields).forEach(function (name) {
        var el = credEl(fields[name]);
        if (!el) return;
        if (!keepFields) el.value = '';
        if (!el.value) {
          el.classList.remove('is-filled');
          edited[name] = false;
        }
      });
      hideReceipt();
      if (hintEl) hintEl.textContent = baseHint;
      gate();
    }
    area.credPasteReset = reset;
    gate();

    // A whole block arriving at once (paste, autofill, an inserted .env) comes
    // through as one input event carrying every character; a person typing
    // comes through one character at a time. Only the former finishes the
    // block, so only the former raises the receipt.
    area.addEventListener('input', function (e) {
      var bulk = !e || e.inputType === 'insertFromPaste' || e.inputType === 'insertFromDrop' ||
        (typeof e.data === 'string' && e.data.length > 1);
      fill(bulk);
    });
    // Some engines fire `paste` before the value lands; re-read next tick.
    area.addEventListener('paste', function () { setTimeout(function () { fill(true); }, 0); });
    // Typing the block out by hand and clicking away still finishes it.
    area.addEventListener('blur', function () { fill(true); });
    // Dropping the downloaded .env file: read it as text and run the same
    // parser. A plain text drop is left to the browser, which inserts it and
    // fires `input`.
    area.addEventListener('dragover', function (e) { e.preventDefault(); });
    area.addEventListener('drop', function (e) {
      var file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (!file) return;
      // A .env file is three short lines. Anything bigger, or anything the
      // browser types as non-text, is not read at all: no readAsText on a
      // 400MB video or a binary a visitor dropped by mistake. A .env file
      // usually reports an empty type, so empty is allowed.
      if (file.size > 65536) return;
      if (file.type && file.type.indexOf('text/') !== 0) return;
      e.preventDefault();
      var reader = new FileReader();
      reader.onload = function () { area.value = String(reader.result || ''); fill(true); };
      reader.readAsText(file);
    });
  }

  // Mirror of swx/creds.py normalize_space: fix what we can in place so the
  // visitor SEES the correction; the server remains the authority.
  function normalizeSpaceInput(raw) {
    var v = String(raw || '').trim().toLowerCase();
    v = v.replace(/^[a-z][a-z0-9+.-]*:\/\//, '').replace(/^\/\//, '');
    v = v.split(/[/?#]/)[0].split(':')[0].replace(/\.+$/, '');
    if (v && v.indexOf('.') === -1) v = v + '.signalwire.com';
    return v;
  }
  // Only plausible hosts get written back — e.g. "demo signalwire com" stays
  // untouched instead of becoming "demo signalwire com.signalwire.com".
  // Shared (via window.applySpaceBlur) by every space input on the site
  // (#connect-space here, plus #cd-space / #wiz-space in workshop.html) so
  // the write-back gate lives in exactly one place.
  var SPACE_HOST_RE = /^[a-z0-9-]+(\.[a-z0-9-]+)+$/;
  function applySpaceBlur(input) {
    if (!input) return;
    var fixed = normalizeSpaceInput(input.value);
    if (fixed && SPACE_HOST_RE.test(fixed) && fixed !== input.value) input.value = fixed;
  }
  if (spaceInput) spaceInput.addEventListener('blur', function () {
    applySpaceBlur(spaceInput);
  });

  var supportsDialog = !!(modal && typeof modal.showModal === 'function');
  var cachedStatus = null; // Promise<{connected, space}>, reset on connect/disconnect.
  var changeListeners = [];

  function notifyChange(status) {
    changeListeners.forEach(function (cb) {
      try { cb(status); } catch (e) { /* listener error should not break the flow */ }
    });
  }

  function showError(message) {
    if (!errorEl) return;
    errorEl.textContent = message;
    errorEl.hidden = false;
  }

  function clearError() {
    if (!errorEl) return;
    errorEl.hidden = true;
    errorEl.textContent = '';
  }

  // Both credential-bearing inputs. The pasted block holds the token too, so
  // it is cleared everywhere the token field is: on close, on cancel, and
  // after every connect attempt. Clearing the block also drops the receipt
  // built from it, so no masked read-back outlives the values it described.
  function clearSecretInputs() {
    if (tokenInput) tokenInput.value = '';
    if (blockInput && blockInput.credPasteReset) blockInput.credPasteReset(true);
    else if (blockInput) blockInput.value = '';
  }

  // Everything the visitor entered, by either path: textarea, receipt, all
  // three fields and their is-filled highlight.
  function clearCredInputs() {
    if (blockInput && blockInput.credPasteReset) {
      blockInput.credPasteReset();   // clears the three fields too
      return;
    }
    clearSecretInputs();
    if (spaceInput) spaceInput.value = '';
    if (projectInput) projectInput.value = '';
  }

  function open() {
    if (!modal) return;
    clearError();
    if (supportsDialog) {
      if (!modal.open) modal.showModal();
    } else {
      modal.setAttribute('data-open', 'true');
    }
  }

  function close() {
    if (!modal) return;
    clearCredInputs();
    if (supportsDialog) {
      if (modal.open) modal.close();
    } else {
      modal.removeAttribute('data-open');
    }
  }

  function renderConnected(space) {
    if (!statusEl) return;
    statusEl.textContent = '';
    var label = document.createElement('span');
    label.textContent = 'Connected: ' + space;
    var disconnectBtn = document.createElement('button');
    disconnectBtn.type = 'button';
    disconnectBtn.id = 'connect-disconnect';
    disconnectBtn.className = 'btn-ghost connect-disconnect';
    disconnectBtn.textContent = 'Disconnect';
    disconnectBtn.addEventListener('click', disconnect);
    statusEl.appendChild(label);
    statusEl.appendChild(disconnectBtn);
    statusEl.hidden = false;
    if (openBtn) openBtn.hidden = true;
  }

  function renderDisconnected() {
    if (statusEl) {
      statusEl.textContent = '';
      statusEl.hidden = true;
    }
    if (openBtn) openBtn.hidden = false;
  }

  function fetchStatus() {
    return fetch('/api/space').then(function (resp) {
      if (!resp.ok) return { connected: false, space: null };
      return resp.json();
    }).catch(function () {
      return { connected: false, space: null };
    });
  }

  function status() {
    if (!cachedStatus) {
      cachedStatus = fetchStatus().then(function (result) {
        if (result.connected) renderConnected(result.space);
        else renderDisconnected();
        return result;
      });
    }
    return cachedStatus;
  }

  function ensureConnected() {
    return status().then(function (result) {
      if (result.connected) return true;
      open();
      return false;
    });
  }

  function onChange(cb) {
    if (typeof cb === 'function') changeListeners.push(cb);
  }

  function disconnect() {
    return fetch('/api/space/disconnect', { method: 'POST' }).then(function (resp) {
      if (!resp.ok) {
        // Server refused; the session may still hold credentials. Keep the
        // cached status untouched, keep the Disconnect button rendered for
        // a retry, and surface a short note next to it.
        return status().then(function (current) {
          if (current.connected) renderConnected(current.space);
          if (statusEl) {
            var note = document.createElement('span');
            note.className = 'connect-note';
            note.textContent = 'Disconnect failed. Try again.';
            statusEl.appendChild(note);
          }
          return current;
        });
      }
      cachedStatus = Promise.resolve({ connected: false, space: null });
      renderDisconnected();
      notifyChange({ connected: false, space: null });
      return { connected: false, space: null };
    });
  }

  function submit(event) {
    event.preventDefault();
    clearError();
    var body = {
      space: spaceInput ? spaceInput.value.trim() : '',
      project_id: projectInput ? projectInput.value.trim() : '',
      token: tokenInput ? tokenInput.value : '',
      // Sent as a backstop: the server fills only the fields left empty, so
      // anything the visitor typed still wins. It is parsed and dropped
      // there, never logged or stored.
      block: blockInput ? blockInput.value : ''
    };
    fetch('/api/space/connect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (resp) {
      return resp.json().then(function (data) { return { resp: resp, data: data }; });
    }).then(function (result) {
      clearSecretInputs();
      if (result.resp.ok) {
        var connected = { connected: true, space: result.data.space };
        cachedStatus = Promise.resolve(connected);
        renderConnected(result.data.space);
        close();
        notifyChange(connected);
      } else {
        var detail = result.data && result.data.detail;
        showError(typeof detail === 'string' ? detail : 'SignalWire rejected these credentials.');
      }
    }).catch(function () {
      clearSecretInputs();
      showError('Could not reach the server. Try again.');
    });
  }

  // needs_connected can arrive nested ({"detail": {"needs_connected": true}},
  // the shape FastAPI produces for our HTTPException) or flat
  // ({"needs_connected": true}), so check both before deciding to open.
  function needsConnected(body) {
    if (!body || typeof body !== 'object') return false;
    if (body.needs_connected) return true;
    if (body.detail && typeof body.detail === 'object' && body.detail.needs_connected) return true;
    return false;
  }

  // provisionFetch(url, opts): fetch wrapper for provisioning calls.
  //
  // Contract for consumers (Task 9 and beyond):
  // - Always resolves with the ORIGINAL Response object, regardless of HTTP
  //   status. 403s included: they are never swallowed, transformed, or
  //   replaced. Callers read resp.status / resp.json() exactly as with fetch.
  // - On a 403 whose JSON body signals needs_connected (nested
  //   {"detail": {"needs_connected": true}} or flat {"needs_connected": true}),
  //   the connect modal opens as a fire-and-forget side effect. It runs on a
  //   clone of the response and never blocks or alters the returned promise.
  // - A genuine network failure still REJECTS: the underlying fetch rejection
  //   is not caught here, so callers keep their own .catch() semantics.
  function provisionFetch(url, opts) {
    return fetch(url, opts).then(function (resp) {
      if (resp.status === 403) {
        resp.clone().json().then(function (body) {
          if (needsConnected(body)) open();
        }).catch(function () { /* non-JSON 403 body, nothing to inspect */ });
      }
      return resp;
    });
  }

  wireCredPaste(blockInput, {
    space: spaceInput, project_id: projectInput, token: tokenInput
  }, { submit: document.getElementById('connect-submit') });

  if (openBtn) openBtn.addEventListener('click', open);
  if (cancelBtn) cancelBtn.addEventListener('click', close);
  if (form) form.addEventListener('submit', submit);
  if (modal) {
    // Escape dismisses the dialog without running close(), so it clears the
    // same things close() does: the block, the receipt, all three fields and
    // their is-filled highlight. Reopening starts from an empty form.
    modal.addEventListener('cancel', function () { clearCredInputs(); });
    modal.addEventListener('click', function (event) {
      if (event.target === modal) close();
    });
  }

  // ---- "Make it yours" CTA panel (Task 9) ----
  // Delegated clicks so the same handlers cover every _cta.html include on
  // every experience page without per-page wiring.

  function showCtaResult(resultEl, text) {
    if (!resultEl) return;
    resultEl.textContent = text;
    resultEl.hidden = false;
  }

  function appendCtaResult(resultEl, text) {
    if (!resultEl) return;
    resultEl.textContent = resultEl.textContent ? resultEl.textContent + ' ' + text : text;
    resultEl.hidden = false;
  }

  function ctaErrorDetail(data, fallback) {
    var detail = data && data.detail;
    return typeof detail === 'string' ? detail : fallback;
  }

  // "Make it truly yours" next-steps list, built after a successful
  // provision. All nodes are created with createElement/textContent; the
  // clone-source link's href comes only from the card's own data-repo
  // attribute, which the server template sets from the trusted registry.
  function renderLadder(card, key, address) {
    var ladderEl = card.querySelector('.cta-ladder');
    if (!ladderEl) return;
    ladderEl.textContent = ''; // drop any ladder from a prior provision

    var list = document.createElement('ol');
    list.className = 'cta-ladder-list';

    var dialItem = document.createElement('li');
    dialItem.textContent = 'Dial ' + address + ' from your SignalWire dashboard.';
    list.appendChild(dialItem);

    var cloneItem = document.createElement('li');
    var repo = card.getAttribute('data-repo');
    if (repo) {
      var cloneLink = document.createElement('a');
      cloneLink.href = repo;
      cloneLink.target = '_blank';
      cloneLink.rel = 'noopener';
      cloneLink.textContent = 'Clone the source';
      cloneItem.appendChild(cloneLink);
    } else {
      cloneItem.textContent = 'Clone the source.';
    }
    list.appendChild(cloneItem);

    var deployItem = document.createElement('li');
    deployItem.textContent = 'Deploy it anywhere, then point showcase-' + key +
      ' at your own URL from your dashboard.';
    list.appendChild(deployItem);

    ladderEl.appendChild(list);
    ladderEl.hidden = false;
  }

  // Numbers already on the visitor's space. Only reveal the select/assign
  // pair when there is at least one; otherwise there is no purchase path
  // here, so the tier stays hidden.
  function loadNumbersForCard(card) {
    var selectEl = card.querySelector('.cta-number');
    var assignBtn = card.querySelector('.cta-assign');
    if (!selectEl || !assignBtn) return;
    provisionFetch('/api/space/numbers').then(function (resp) {
      if (!resp.ok) return null;
      return resp.json();
    }).then(function (data) {
      var numbers = (data && data.numbers) || [];
      if (numbers.length === 0) return;
      selectEl.textContent = '';
      numbers.forEach(function (n) {
        var opt = document.createElement('option');
        opt.value = n.e164;
        opt.textContent = n.e164;
        selectEl.appendChild(opt);
      });
      selectEl.hidden = false;
      assignBtn.hidden = false;
    }).catch(function () { /* leave the number tier hidden */ });
  }

  function provisionOne(key, resultEl, card) {
    return provisionFetch('/api/space/provision/' + key, { method: 'POST' }).then(function (resp) {
      if (resp.status === 403) return false; // provisionFetch already opened the modal
      return resp.json().then(function (data) {
        if (resp.ok) {
          showCtaResult(resultEl, 'Created ' + data.name + ' in your space. Address: ' + data.address + '.');
          if (card) {
            loadNumbersForCard(card);
            renderLadder(card, key, data.address);
            var deprovisionBtn = card.querySelector('.cta-deprovision');
            if (deprovisionBtn) deprovisionBtn.hidden = false;
          }
          return true;
        }
        showCtaResult(resultEl, ctaErrorDetail(data, 'Could not add this demo to your space.'));
        return false;
      });
    });
  }

  function deprovisionOne(key, resultEl, card) {
    return provisionFetch('/api/space/deprovision/' + key, { method: 'POST' }).then(function (resp) {
      if (resp.status === 403) return false; // provisionFetch already opened the modal
      return resp.json().then(function (data) {
        if (resp.ok) {
          showCtaResult(resultEl, 'Removed ' + data.name + ' from your space.');
          if (card) {
            var deprovisionBtn = card.querySelector('.cta-deprovision');
            if (deprovisionBtn) deprovisionBtn.hidden = true;
            var ladderEl = card.querySelector('.cta-ladder');
            if (ladderEl) {
              ladderEl.textContent = '';
              ladderEl.hidden = true;
            }
          }
          return true;
        }
        showCtaResult(resultEl, ctaErrorDetail(data, 'Could not remove this demo from your space.'));
        return false;
      });
    });
  }

  document.addEventListener('click', function (event) {
    var target = event.target;
    if (!target || !target.closest) return;

    var provisionBtn = target.closest('.cta-provision');
    if (provisionBtn) {
      var key = provisionBtn.getAttribute('data-key');
      var card = provisionBtn.closest('.card');
      var resultEl = card ? card.querySelector('.cta-result') : null;
      ensureConnected().then(function (connected) {
        if (!connected) return;
        provisionOne(key, resultEl, card);
      });
      return;
    }

    var deprovisionBtn = target.closest('.cta-deprovision');
    if (deprovisionBtn) {
      var dkey = deprovisionBtn.getAttribute('data-key');
      var dcard = deprovisionBtn.closest('.card');
      var dresultEl = dcard ? dcard.querySelector('.cta-result') : null;
      ensureConnected().then(function (connected) {
        if (!connected) return;
        deprovisionOne(dkey, dresultEl, dcard);
      });
      return;
    }

    var assignBtn = target.closest('.cta-assign');
    if (assignBtn) {
      var akey = assignBtn.getAttribute('data-key');
      var acard = assignBtn.closest('.card');
      var selectEl = acard ? acard.querySelector('.cta-number') : null;
      var aresultEl = acard ? acard.querySelector('.cta-result') : null;
      if (!selectEl || !selectEl.value) return;
      var e164 = selectEl.value;
      ensureConnected().then(function (connected) {
        if (!connected) return;
        provisionFetch('/api/space/assign/' + akey, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ e164: e164 })
        }).then(function (resp) {
          if (resp.status === 403) return; // modal already opened
          return resp.json().then(function (data) {
            if (resp.ok) {
              appendCtaResult(aresultEl, 'Number ' + data.e164 + ' now rings this demo.');
            } else {
              appendCtaResult(aresultEl, ctaErrorDetail(data, 'Could not assign this number.'));
            }
          });
        });
      });
    }
  });

  var provisionAllBtn = document.getElementById('cta-provision-all');
  if (provisionAllBtn) {
    provisionAllBtn.addEventListener('click', function () {
      var keys = (provisionAllBtn.getAttribute('data-keys') || '')
        .split(',').map(function (k) { return k.trim(); }).filter(Boolean);
      var resultEl = document.getElementById('cta-provision-all-result');
      ensureConnected().then(function (connected) {
        if (!connected) return;
        provisionAllBtn.disabled = true;
        var succeeded = 0;
        var failed = 0;
        // One demo at a time, in sequence, so the visitor's space is never
        // hit with a burst of concurrent provisioning calls.
        var chain = Promise.resolve();
        keys.forEach(function (key) {
          chain = chain.then(function () {
            return provisionFetch('/api/space/provision/' + key, { method: 'POST' }).then(function (resp) {
              if (resp.status === 403) return;
              return resp.json().then(function () {
                if (resp.ok) succeeded += 1;
                else failed += 1;
              });
            });
          });
        });
        chain.then(function () {
          provisionAllBtn.disabled = false;
          var text = succeeded > 0
            ? 'Added ' + succeeded + ' of ' + keys.length + ' demos to your space.'
            : 'Could not add any demos to your space.';
          if (failed > 0 && succeeded > 0) text += ' ' + failed + ' failed.';
          showCtaResult(resultEl, text);
        });
      });
    });
  }

  window.showcaseConnect = {
    open: open,
    close: close,
    status: status,
    ensureConnected: ensureConnected,
    onChange: onChange,
    provisionFetch: provisionFetch
  };
  window.provisionFetch = provisionFetch;
  // Shared with the workshop drawer (#cd-space) and onboarding wizard
  // (#wiz-space) so all three space inputs correct on blur identically,
  // through the one gated write-back path, without duplicating either the
  // normalize_space mirror or the "is this plausibly a host" gate.
  window.normalizeSpaceInput = normalizeSpaceInput;
  window.applySpaceBlur = applySpaceBlur;
  // Shared with the workshop connect drawer (#cd-block) and the onboarding
  // wizard (#wiz-block): one parser, one set of mapping rules, one place
  // where a pasted Dashboard block turns into filled fields.
  window.parseCredBlock = parseCredBlock;
  window.wireCredPaste = wireCredPaste;
  // Back to an empty paste panel on close / cancel / a finished connect, so
  // no surface leaves a token (or a receipt describing one) behind. Pass a
  // truthy second argument to drop only the pasted block and its receipt.
  window.resetCredPaste = function (ref, keepFields) {
    var area = credEl(ref);
    if (area && area.credPasteReset) area.credPasteReset(keepFields);
  };
  window.maskCredToken = maskCredToken;

  status();
})();
