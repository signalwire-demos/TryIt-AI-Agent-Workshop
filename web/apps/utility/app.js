/* Volt Electric Dashboard */

const API = '/api/experiences/utility';
let currentTab = 'overview';
let refreshInterval = null;

// ── Call state ──────────────────────────────────────────
let callClient = null;
let callSession = null;
let callConnected = false;
let callAutoHangupTimer = null;
const CALL_AUTO_HANGUP_MS = 180000; // 180s — no ghost calls

// ── Init ────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  setupNavigation();
  setupSearch();
  setupModal();
  setupCall();
  loadAll();
  refreshInterval = setInterval(loadAll, 30000);
});

window.addEventListener('pagehide', () => {
  if (callSession) {
    try { callSession.hangup(); } catch (e) { /* ignore */ }
  }
});

// ── Call CTA ────────────────────────────────────────────

function setupCall() {
  document.getElementById('call-btn').addEventListener('click', startCall);
  document.getElementById('hangup-btn').addEventListener('click', endCall);
}

function setCallStatus(state, text) {
  const el = document.getElementById('call-status');
  el.className = `call-status ${state}`;
  document.getElementById('call-status-text').textContent = text;
}

function setCallButtons(connecting, connected) {
  document.getElementById('call-btn').disabled = connecting || connected;
  document.getElementById('call-btn').style.display = connected ? 'none' : 'inline-flex';
  document.getElementById('hangup-btn').style.display = connected ? 'inline-flex' : 'none';
}

// ── v4 helpers (pattern from upstream ginospizza web/app.js, rc.5) ──

let callSubscriptions = [];
let lastRemoteSig = '';

function trackSub(sub) {
  if (sub) callSubscriptions.push(sub);
  return sub;
}

// isConnected$ replays its current value; it never errors on bad credentials,
// so the wait needs its own timeout.
function waitForConnected(client, timeoutMs) {
  return new Promise((resolve, reject) => {
    let settled = false;
    let sub = null;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      if (sub) { try { sub.unsubscribe(); } catch (e) { /* ignore */ } }
      reject(new Error('Timed out waiting for SignalWire connection'));
    }, timeoutMs);
    sub = client.isConnected$.subscribe(connected => {
      if (connected && !settled) {
        settled = true;
        clearTimeout(timer);
        setTimeout(() => { if (sub) { try { sub.unsubscribe(); } catch (e) { /* ignore */ } } }, 0);
        resolve();
      }
    });
  });
}

// rc builds do not render media for you: play the remote stream through our own
// <audio>. Re-attach when the track set changes (the SDK re-emits the same
// MediaStream object as tracks arrive).
function attachRemoteAudio(stream) {
  if (!stream) return;
  const el = document.getElementById('call-audio');
  if (!el) return;
  const sig = stream.getTracks().map(t => t.kind + ':' + t.id).sort().join(',');
  if (sig === lastRemoteSig) return;
  lastRemoteSig = sig;
  el.srcObject = stream;
  el.play().catch(e => console.log('Remote audio play blocked:', e.message));
}

function onCallConnected() {
  if (callConnected) return;
  callConnected = true;
  setCallStatus('connected', 'Connected');
  setCallButtons(false, true);
  callAutoHangupTimer = setTimeout(() => {
    endCall();
  }, CALL_AUTO_HANGUP_MS);
}

async function startCall() {
  if (callConnected || callClient) return;

  setCallStatus('connecting', 'Getting token...');
  setCallButtons(true, false);

  try {
    const tokenResp = await fetch('/api/token/utility');
    const tokenData = await tokenResp.json();
    if (!tokenResp.ok || tokenData.error) throw new Error(tokenData.error || `HTTP ${tokenResp.status}`);
    if (!tokenData.token || !tokenData.address) throw new Error('Token response missing token/address');

    setCallStatus('connecting', 'Connecting...');

    // Read at click time: /apps/_bridge.js has swapped in its subclass by now.
    const SW = window.SignalWire;
    if (!SW || typeof SW.SignalWire !== 'function') throw new Error('SignalWire v4 SDK not loaded');
    callClient = new SW.SignalWire(new SW.StaticCredentialProvider({ token: tokenData.token }));
    if (callClient.errors$) {
      trackSub(callClient.errors$.subscribe(e => { if (e) console.error('SDK error:', e.code, e.message); }));
    }

    await waitForConnected(callClient, 15000);

    // Address first, options second. Audio-only.
    callSession = await callClient.dial(tokenData.address, {
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: false
      },
      video: false,
      receiveAudio: true,
      receiveVideo: false,
      userVariables: {
        userName: 'Web Client',
        interface: 'web-ui',
        timestamp: new Date().toISOString()
      }
    });

    // A call that wedges before 'connected' can still be hung up.
    document.getElementById('hangup-btn').style.display = 'inline-flex';

    trackSub(callSession.remoteStream$.subscribe(attachRemoteAudio));
    trackSub(callSession.status$.subscribe({
      next: (status) => {
        if (status === 'connected') {
          onCallConnected();
        } else if (status === 'disconnected' || status === 'failed' || status === 'destroyed') {
          handleCallEnded();
        }
      },
      complete: () => handleCallEnded()
    }));
  } catch (error) {
    console.error('Call connection error:', error);
    handleCallEnded();
    setCallStatus('error', 'Connection failed');
  }
}

async function endCall() {
  if (callSession) {
    try {
      await callSession.hangup();
    } catch (error) {
      console.error('Hangup error:', error);
    }
  }
  handleCallEnded();
}

function handleCallEnded() {
  if (callAutoHangupTimer) {
    clearTimeout(callAutoHangupTimer);
    callAutoHangupTimer = null;
  }
  callSubscriptions.forEach(s => { try { s.unsubscribe(); } catch (e) { /* ignore */ } });
  callSubscriptions = [];
  if (callClient) {
    try { callClient.disconnect(); } catch (e) { /* ignore */ }
  }
  const audio = document.getElementById('call-audio');
  if (audio) audio.srcObject = null;
  lastRemoteSig = '';

  const wasConnected = callConnected;
  callConnected = false;
  callSession = null;
  callClient = null;
  setCallStatus('idle', 'Not connected');
  setCallButtons(false, false);

  // Refresh immediately so any voice-created record shows up right away.
  if (wasConnected) loadAll();
}

function setupNavigation() {
  document.querySelectorAll('.nav-item[data-tab]').forEach(item => {
    item.addEventListener('click', () => {
      const tab = item.dataset.tab;
      switchTab(tab);
    });
  });
}

function switchTab(tab) {
  currentTab = tab;
  document.querySelectorAll('.nav-item').forEach(n => n.classList.remove('active'));
  document.querySelector(`.nav-item[data-tab="${tab}"]`)?.classList.add('active');

  document.querySelectorAll('.tab-content').forEach(t => t.style.display = 'none');
  const el = document.getElementById(`tab-${tab}`);
  if (el) el.style.display = 'block';

  const titles = {
    'overview': 'Overview',
    'customers': 'Customers',
    'outages': 'Outages',
    'service-requests': 'Service Requests',
    'payments': 'Payments'
  };
  document.getElementById('page-title').textContent = titles[tab] || tab;
  loadTabData(tab);
}

function setupSearch() {
  let searchTimer;
  const searchInput = document.getElementById('customer-search');
  searchInput.addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadCustomers(), 300);
  });
  document.getElementById('customer-status-filter').addEventListener('change', () => loadCustomers());
  document.getElementById('sr-status-filter').addEventListener('change', () => loadServiceRequests());
  document.getElementById('create-outage-btn').addEventListener('click', createOutagePrompt);
}

function setupModal() {
  document.getElementById('modal-close').addEventListener('click', closeModal);
  document.getElementById('customer-modal').addEventListener('click', (e) => {
    if (e.target.id === 'customer-modal') closeModal();
  });
}

// ── Data Loading ────────────────────────────────────────

async function fetchJSON(url) {
  const resp = await fetch(API + url);
  return resp.json();
}

async function loadAll() {
  await Promise.all([
    loadStats(),
    loadPhone(),
    loadTabData(currentTab)
  ]);
  document.getElementById('last-updated-text').textContent =
    'Updated ' + new Date().toLocaleTimeString();
}

async function loadTabData(tab) {
  switch (tab) {
    case 'overview': await Promise.all([loadStats(), loadOverviewOutages()]); break;
    case 'customers': await loadCustomers(); break;
    case 'outages': await loadOutages(); break;
    case 'service-requests': await loadServiceRequests(); break;
    case 'payments': await loadPayments(); break;
  }
}

async function loadPhone() {
  try {
    const data = await fetchJSON('/api/phone');
    const el = document.getElementById('phone-display');
    el.textContent = data.phone_number || '—';
  } catch (e) { /* ignore */ }
}

// ── Stats ───────────────────────────────────────────────

async function loadStats() {
  try {
    const data = await fetchJSON('/api/stats');
    const grid = document.getElementById('stats-grid');
    grid.innerHTML = `
      <div class="stat-card">
        <div class="stat-label">Total Customers</div>
        <div class="stat-value">${data.total_customers}</div>
        <div class="stat-sub">${data.active_customers} active</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Active Outages</div>
        <div class="stat-value">${data.active_outages}</div>
        <div class="stat-sub">
          ${data.active_outages > 0
            ? `<span class="stat-indicator warn">&#9679; Crews dispatched</span>`
            : `<span class="stat-indicator up">&#10003; All clear</span>`
          }
        </div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Pending Requests</div>
        <div class="stat-value">${data.pending_requests}</div>
        <div class="stat-sub">Start / stop / move</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Outstanding Balance</div>
        <div class="stat-value money">$${data.outstanding_balance.toLocaleString('en-US', {minimumFractionDigits: 2})}</div>
        <div class="stat-sub">${data.past_due_accounts} past due accounts</div>
      </div>
    `;

    // Update outage badge
    const badge = document.querySelector('.outage-badge');
    if (data.active_outages > 0) {
      badge.textContent = data.active_outages;
      badge.style.display = 'inline';
    } else {
      badge.style.display = 'none';
    }
  } catch (e) {
    console.error('Failed to load stats:', e);
  }
}

// ── Overview Outages ────────────────────────────────────

async function loadOverviewOutages() {
  try {
    const data = await fetchJSON('/api/outages');
    const container = document.getElementById('overview-outages');
    const active = (data.outages || []).filter(o => o.status === 'active' || o.status === 'scheduled');

    if (active.length === 0) {
      container.innerHTML = '<div class="empty-state">No active outages</div>';
      return;
    }

    container.innerHTML = `<table>
      <thead>
        <tr>
          <th>Zone</th>
          <th>Description</th>
          <th>Status</th>
          <th>Affected</th>
          <th>Est. Restoration</th>
        </tr>
      </thead>
      <tbody>${active.map(o => `
        <tr>
          <td><strong>${esc(o.zone)}</strong></td>
          <td>${esc(o.description)}</td>
          <td><span class="badge badge-${statusClass(o.status)}">${esc(o.status)}</span></td>
          <td class="mono">${esc(o.affected_customers)}</td>
          <td class="mono">${formatTime(o.estimated_restoration)}</td>
        </tr>
      `).join('')}</tbody>
    </table>`;
  } catch (e) {
    console.error('Failed to load outages:', e);
  }
}

// ── Customers ───────────────────────────────────────────

async function loadCustomers() {
  try {
    const search = document.getElementById('customer-search').value;
    const status = document.getElementById('customer-status-filter').value;
    let url = '/api/customers?';
    if (search) url += `search=${encodeURIComponent(search)}&`;
    if (status) url += `status=${encodeURIComponent(status)}&`;

    const data = await fetchJSON(url);
    const tbody = document.getElementById('customers-tbody');

    if (!data.customers || data.customers.length === 0) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty-state">No customers found</td></tr>';
      return;
    }

    tbody.innerHTML = data.customers.map(c => `
      <tr class="clickable" onclick="showCustomerDetail(${c.customer_id})">
        <td class="mono">${esc(c.account_number)}</td>
        <td><strong>${esc(c.first_name)} ${esc(c.last_name)}</strong></td>
        <td class="mono">${formatPhone(c.phone)}</td>
        <td>${esc(c.zone)}</td>
        <td><span class="badge badge-${c.service_status}">${c.service_status.replace(/_/g, ' ')}</span></td>
        <td><span class="badge badge-${c.account_status}">${c.account_status.replace(/_/g, ' ')}</span></td>
        <td>${esc(c.rate_plan)}</td>
      </tr>
    `).join('');
  } catch (e) {
    console.error('Failed to load customers:', e);
  }
}

// ── Customer Detail Modal ───────────────────────────────

async function showCustomerDetail(customerId) {
  const data = await fetchJSON(`/api/customers/${customerId}`);
  if (!data.success) return;

  const c = data.customer;
  document.getElementById('modal-title').textContent = `${c.first_name} ${c.last_name} — ${c.account_number}`;

  let html = `
    <div class="detail-grid">
      <div class="detail-item">
        <span class="detail-label">Account</span>
        <span class="detail-value mono">${esc(c.account_number)}</span>
      </div>
      <div class="detail-item">
        <span class="detail-label">Phone</span>
        <span class="detail-value mono">${formatPhone(c.phone)}</span>
      </div>
      <div class="detail-item">
        <span class="detail-label">Email</span>
        <span class="detail-value">${esc(c.email)}</span>
      </div>
      <div class="detail-item">
        <span class="detail-label">PIN</span>
        <span class="detail-value mono">${esc(c.pin)}</span>
      </div>
      <div class="detail-item">
        <span class="detail-label">Address</span>
        <span class="detail-value">${esc(c.service_address)}, ${esc(c.city)}, ${esc(c.state)} ${esc(c.zip)}</span>
      </div>
      <div class="detail-item">
        <span class="detail-label">Zone</span>
        <span class="detail-value">${esc(c.zone)}</span>
      </div>
      <div class="detail-item">
        <span class="detail-label">Service Status</span>
        <span class="detail-value"><span class="badge badge-${c.service_status}">${c.service_status.replace(/_/g, ' ')}</span></span>
      </div>
      <div class="detail-item">
        <span class="detail-label">Account Status</span>
        <span class="detail-value"><span class="badge badge-${c.account_status}">${c.account_status.replace(/_/g, ' ')}</span></span>
      </div>
    </div>
  `;

  // Billing
  if (data.billing && data.billing.length > 0) {
    html += `<div class="detail-section"><h4>Billing History</h4>
      <table>
        <thead><tr><th>Period</th><th>Usage</th><th>Amount</th><th>Due</th><th>Status</th></tr></thead>
        <tbody>${data.billing.map(b => `
          <tr>
            <td class="mono">${esc(b.billing_period)}</td>
            <td class="mono">${b.usage_kwh.toFixed(1)} kWh</td>
            <td class="mono">$${b.amount_due.toFixed(2)}</td>
            <td class="mono">${esc(b.due_date)}</td>
            <td><span class="badge badge-${b.status}">${b.status}</span></td>
          </tr>
        `).join('')}</tbody>
      </table>
    </div>`;
  }

  // Payments
  if (data.payments && data.payments.length > 0) {
    html += `<div class="detail-section"><h4>Payments</h4>
      <table>
        <thead><tr><th>Confirmation</th><th>Amount</th><th>Method</th><th>Date</th></tr></thead>
        <tbody>${data.payments.map(p => `
          <tr>
            <td class="mono">${esc(p.confirmation_number)}</td>
            <td class="mono">$${p.amount.toFixed(2)}</td>
            <td>${esc(p.payment_method)}</td>
            <td class="mono">${esc(p.payment_date)}</td>
          </tr>
        `).join('')}</tbody>
      </table>
    </div>`;
  }

  // Service Requests
  if (data.service_requests && data.service_requests.length > 0) {
    html += `<div class="detail-section"><h4>Service Requests</h4>
      <table>
        <thead><tr><th>Type</th><th>Status</th><th>Date</th><th>Notes</th></tr></thead>
        <tbody>${data.service_requests.map(r => `
          <tr>
            <td>${esc(r.request_type)}</td>
            <td><span class="badge badge-${r.status}">${r.status}</span></td>
            <td class="mono">${esc(r.requested_date)}</td>
            <td>${esc(r.notes || '')}</td>
          </tr>
        `).join('')}</tbody>
      </table>
    </div>`;
  }

  document.getElementById('modal-body').innerHTML = html;
  document.getElementById('customer-modal').classList.remove('hidden');
}

function closeModal() {
  document.getElementById('customer-modal').classList.add('hidden');
}
window.showCustomerDetail = showCustomerDetail;

// ── Outages ─────────────────────────────────────────────

async function loadOutages() {
  try {
    const data = await fetchJSON('/api/outages');
    const outages = data.outages || [];

    // Outage cards (active + scheduled)
    const active = outages.filter(o => o.status === 'active' || o.status === 'scheduled');
    const grid = document.getElementById('outage-grid');
    if (active.length === 0) {
      grid.innerHTML = '<div class="empty-state" style="grid-column:1/-1">No active outages</div>';
    } else {
      grid.innerHTML = active.map(o => `
        <div class="outage-card ${statusClass(o.status)}">
          <div class="outage-header">
            <span class="outage-zone">${esc(o.zone)}</span>
            <span class="badge badge-${statusClass(o.status)}">${esc(o.status)}</span>
          </div>
          <div class="outage-desc">${esc(o.description)}</div>
          <div class="outage-meta">
            <div class="outage-meta-row">
              <span class="label">Affected</span>
              <span class="value">${esc(o.affected_customers)} customers</span>
            </div>
            <div class="outage-meta-row">
              <span class="label">Reported</span>
              <span class="value">${formatTime(o.reported_at)}</span>
            </div>
            <div class="outage-meta-row">
              <span class="label">Est. Restoration</span>
              <span class="value">${formatTime(o.estimated_restoration)}</span>
            </div>
          </div>
        </div>
      `).join('');
    }

    // All outages table
    const tbody = document.getElementById('outages-tbody');
    tbody.innerHTML = outages.map(o => `
      <tr>
        <td class="mono">${o.outage_id}</td>
        <td><strong>${esc(o.zone)}</strong></td>
        <td>${esc(o.description)}</td>
        <td><span class="badge badge-${statusClass(o.status)}">${esc(o.status)}</span></td>
        <td class="mono">${esc(o.affected_customers)}</td>
        <td class="mono">${formatTime(o.reported_at)}</td>
        <td class="mono">${formatTime(o.estimated_restoration)}</td>
        <td>${o.status === 'active'
          ? `<button class="btn btn-sm" onclick="resolveOutage(${o.outage_id})">Resolve</button>`
          : '—'
        }</td>
      </tr>
    `).join('');
  } catch (e) {
    console.error('Failed to load outages:', e);
  }
}

async function resolveOutage(id) {
  await fetch(`${API}/api/outages/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status: 'resolved' })
  });
  loadOutages();
  loadStats();
}
window.resolveOutage = resolveOutage;

function createOutagePrompt() {
  const zone = prompt('Zone (e.g. Zone A):');
  if (!zone) return;
  const desc = prompt('Description:');
  if (!desc) return;
  const eta = prompt('Estimated restoration (e.g. 2 hours):');

  fetch(`${API}/api/outages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      zone: zone,
      description: desc,
      estimated_restoration: eta || null
    })
  }).then(() => {
    loadOutages();
    loadStats();
  });
}

// ── Service Requests ────────────────────────────────────

async function loadServiceRequests() {
  try {
    const status = document.getElementById('sr-status-filter').value;
    let url = '/api/service-requests';
    if (status) url += `?status=${encodeURIComponent(status)}`;

    const data = await fetchJSON(url);
    const tbody = document.getElementById('sr-tbody');
    const requests = data.requests || [];

    if (requests.length === 0) {
      tbody.innerHTML = '<tr><td colspan="8" class="empty-state">No service requests found</td></tr>';
      return;
    }

    tbody.innerHTML = requests.map(r => `
      <tr>
        <td class="mono">${r.request_id}</td>
        <td><strong>${esc(r.first_name)} ${esc(r.last_name)}</strong><br><span class="mono" style="font-size:11px;color:var(--fg-muted)">${esc(r.account_number)}</span></td>
        <td>${esc(r.request_type)}</td>
        <td><span class="badge badge-${r.status}">${r.status}</span></td>
        <td class="mono">${esc(r.requested_date)}</td>
        <td>${esc(r.current_address || '—')}</td>
        <td>${r.new_address ? esc(r.new_address) + ', ' + esc(r.new_city || '') + ' ' + esc(r.new_state || '') + ' ' + esc(r.new_zip || '') : '—'}</td>
        <td class="mono">${formatTime(r.created_at)}</td>
      </tr>
    `).join('');
  } catch (e) {
    console.error('Failed to load service requests:', e);
  }
}

// ── Payments ────────────────────────────────────────────

async function loadPayments() {
  try {
    const data = await fetchJSON('/api/payments');
    const tbody = document.getElementById('payments-tbody');
    const payments = data.payments || [];

    if (payments.length === 0) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty-state">No payments found</td></tr>';
      return;
    }

    tbody.innerHTML = payments.map(p => `
      <tr>
        <td class="mono">${esc(p.confirmation_number)}</td>
        <td><strong>${esc(p.first_name)} ${esc(p.last_name)}</strong><br><span class="mono" style="font-size:11px;color:var(--fg-muted)">${esc(p.account_number)}</span></td>
        <td class="mono">$${p.amount.toFixed(2)}</td>
        <td>${esc(p.payment_method.replace(/_/g, ' '))}</td>
        <td class="mono">${esc(p.payment_date)}</td>
      </tr>
    `).join('');
  } catch (e) {
    console.error('Failed to load payments:', e);
  }
}

// ── Helpers ─────────────────────────────────────────────

// Status doubles as a CSS class; anything outside a plain slug is dropped.
function statusClass(s) {
  return /^[a-z_]+$/.test(String(s || '')) ? s : '';
}

function esc(s) {
  if (s == null) return '';
  const div = document.createElement('div');
  div.textContent = String(s);
  return div.innerHTML;
}

function formatPhone(phone) {
  if (!phone) return '—';
  const p = phone.replace(/\D/g, '');
  if (p.length === 10) return `(${p.slice(0,3)}) ${p.slice(3,6)}-${p.slice(6)}`;
  return phone;
}

function formatTime(ts) {
  if (!ts) return '—';
  try {
    const d = new Date(ts);
    if (isNaN(d.getTime())) return esc(ts);
    const now = new Date();
    const diffMs = now - d;
    const diffH = Math.round(diffMs / 3600000);

    if (diffH >= 0 && diffH < 24) {
      if (diffH === 0) {
        const diffM = Math.round(diffMs / 60000);
        if (diffM < 1) return 'just now';
        return `${diffM}m ago`;
      }
      return `${diffH}h ago`;
    }
    if (diffH < 0 && diffH > -24) {
      return `in ${Math.abs(diffH)}h`;
    }
    return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  } catch (e) {
    return esc(ts);
  }
}
