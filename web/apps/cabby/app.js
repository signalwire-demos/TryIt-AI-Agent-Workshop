/* Cabby Dashboard */

const API = '/api/experiences/cabby';

let allBookings = [];
let currentFilter = 'all';

// ── Call state (copied from the utility dashboard's click-to-call wiring) ──
let callClient = null;
let callSession = null;
let callConnected = false;
let callAutoHangupTimer = null;
const CALL_AUTO_HANGUP_MS = 180000; // 180s — no ghost calls

document.addEventListener('DOMContentLoaded', () => {
  setupCall();
  setupFilters();
  document.getElementById('refresh-btn').addEventListener('click', fetchBookings);
  loadPhone();
  fetchBookings();
  setInterval(fetchBookings, 30000);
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

async function startCall() {
  if (callConnected) return;

  setCallStatus('connecting', 'Getting token...');
  setCallButtons(true, false);

  try {
    const tokenResp = await fetch('/api/token/cabby');
    const tokenData = await tokenResp.json();
    if (tokenData.error) throw new Error(tokenData.error);

    setCallStatus('connecting', 'Connecting...');

    callClient = await window.SignalWire.SignalWire({
      token: tokenData.token,
      logLevel: 'debug'
    });

    callSession = await callClient.dial({
      to: tokenData.address,
      rootElement: document.getElementById('call-audio'),
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: false
      },
      video: false,
      negotiateVideo: false,
      userVariables: {
        userName: 'Web Client',
        interface: 'web-ui',
        timestamp: new Date().toISOString()
      }
    });

    callSession.on('room.joined', () => {
      callConnected = true;
      setCallStatus('connected', 'Connected');
      setCallButtons(false, true);
      callAutoHangupTimer = setTimeout(() => {
        endCall();
      }, CALL_AUTO_HANGUP_MS);
    });

    callSession.on('room.left', () => handleCallEnded());
    callSession.on('destroy', () => handleCallEnded());
    callSession.on('disconnected', () => handleCallEnded());

    await callSession.start();
  } catch (error) {
    console.error('Call connection error:', error);
    setCallStatus('error', 'Connection failed');
    setCallButtons(false, false);
    handleCallEnded();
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
  const wasConnected = callConnected;
  callConnected = false;
  callSession = null;
  callClient = null;
  setCallStatus('idle', 'Not connected');
  setCallButtons(false, false);

  // Refresh immediately so a voice-created booking shows up right away.
  if (wasConnected) fetchBookings();
}

// ── Vanity number (display only — dialing goes through /api/token/cabby) ──

async function loadPhone() {
  try {
    const resp = await fetch(`${API}/api/phone`);
    const data = await resp.json();
    if (data.display) {
      document.getElementById('vanity-number').textContent = data.display;
    }
  } catch (e) { /* ignore */ }
}

// ── Bookings ────────────────────────────────────────────

async function fetchBookings() {
  try {
    const resp = await fetch(`${API}/api/bookings`);
    const data = await resp.json();
    allBookings = data.bookings || [];
    updateStats();
    renderTable();
  } catch (e) {
    document.getElementById('bookings-body').innerHTML =
      '<tr><td colspan="7" class="empty-state"><p>Failed to load bookings</p><small>' + e.message + '</small></td></tr>';
  }
}

function updateStats() {
  const counts = { pending: 0, confirmed: 0, completed: 0, cancelled: 0 };
  let revenue = 0;
  allBookings.forEach(b => {
    if (counts[b.status] !== undefined) counts[b.status]++;
    if (b.status !== 'cancelled' && b.fare_estimate) revenue += b.fare_estimate;
  });
  document.getElementById('stat-pending').textContent = counts.pending;
  document.getElementById('stat-confirmed').textContent = counts.confirmed;
  document.getElementById('stat-completed').textContent = counts.completed;
  document.getElementById('stat-cancelled').textContent = counts.cancelled;
  document.getElementById('stat-revenue').textContent = '$' + revenue.toFixed(2);
}

function timeAgo(dateStr) {
  // SQLite's datetime('now') stores "YYYY-MM-DD HH:MM:SS" (space-separated).
  // Safari's Date parser rejects that with a trailing "Z"; swap the space
  // for "T" first so it reads as ISO-8601 UTC in every browser.
  const d = new Date(dateStr.replace(' ', 'T') + 'Z');
  const now = new Date();
  const diff = Math.floor((now - d) / 1000);
  if (diff < 60) return 'just now';
  if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
  if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
  return Math.floor(diff / 86400) + 'd ago';
}

function formatDuration(seconds) {
  if (!seconds) return '-';
  const m = Math.round(seconds / 60);
  return m + ' min';
}

function esc(s) {
  if (s == null) return '';
  const div = document.createElement('div');
  div.textContent = String(s);
  return div.innerHTML;
}

function renderTable() {
  const filtered = currentFilter === 'all'
    ? allBookings
    : allBookings.filter(b => b.status === currentFilter);

  const tbody = document.getElementById('bookings-body');

  if (filtered.length === 0) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty-state"><p>No bookings found</p><small>Bookings made via phone calls will appear here</small></td></tr>';
    return;
  }

  tbody.innerHTML = filtered.map(b => `
    <tr>
      <td>${b.id}</td>
      <td><strong>${esc(b.customer_name)}</strong><br><span class="time-ago">${esc(b.customer_phone)}</span></td>
      <td class="addr">
        <span class="addr-from">${esc(b.pickup_address)}</span>
        <span class="addr-to">${esc(b.destination_address)}</span>
      </td>
      <td class="fare">${b.fare_estimate ? '$' + b.fare_estimate.toFixed(2) : '-'}</td>
      <td>${formatDuration(b.duration_seconds)}</td>
      <td><span class="badge ${b.status}">${b.status}</span></td>
      <td><span class="time-ago">${timeAgo(b.created_at)}</span></td>
    </tr>
  `).join('');
}

function setupFilters() {
  document.querySelectorAll('.filter-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentFilter = btn.dataset.filter;
      renderTable();
    });
  });
}
