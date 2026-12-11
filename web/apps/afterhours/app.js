/**
 * ===============================================================================
 * Wire Heating and Air - After-Hours Service Frontend
 * ===============================================================================
 *
 * Handles WebRTC connection to the after-hours service agent and displays
 * service requests in real-time. Uses @signalwire/js v4 (4.0.0-rc.5).
 *
 * Ported from signalwire-demos/afterhours web/app.js (v4 migration 257317d,
 * voice picker b25612f/918b24d, theme picker dea0837/12c5c20, rc.5 12de3e5).
 * Showcase adaptations: the token/requests/config endpoints are the showcase's
 * own, the dial keeps AGC off, the voice pick rides the dial (never the token),
 * the default theme is the showcase's original look, and there is no build
 * footer.
 *
 * ===============================================================================
 */

// -------------------------------------------------------------------------------
// Global State
// -------------------------------------------------------------------------------

let client = null;
let call = null;
let currentToken = null;
let currentDestination = null;
let isConnected = false;
let isConnecting = false;

// v4: track every RxJS Subscription so teardown can unsubscribe them all
let subscriptions = [];
let remoteVideoEl = null;
let lastRemoteSig = '';
let teardownDone = true;


// -------------------------------------------------------------------------------
// Voice picker (per visitor)
// -------------------------------------------------------------------------------
// The pick lives in THIS browser's localStorage and goes to the agent as
// userVariables.voice on the dial. The agent (experiences/afterhours/agent.py)
// checks it against the same two JSON lists and applies it to that one call,
// so one visitor's choice never reaches another caller. Upstream instead sent
// it on the token request and stored it server-side for everyone.

// Must match DEFAULT_VOICE in experiences/afterhours/agent.py.
const DEFAULT_VOICE_ID = 'elevenlabs.adam';

let afterhoursSettings = {
    voiceSelection: null  // Set after loading voices
};

try {
    const savedSettings = localStorage.getItem('afterhoursSettings');
    if (savedSettings) {
        // Guard the shape: JSON.parse('null') / '"x"' would replace the object
        // and the next property read would throw at module scope.
        const parsed = JSON.parse(savedSettings);
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
            afterhoursSettings = parsed;
        } else {
            console.warn('Ignoring malformed afterhoursSettings in localStorage:', parsed);
        }
    }
} catch (e) {
    console.error('Error reading afterhoursSettings:', e);
}

function saveSettings() {
    try { localStorage.setItem('afterhoursSettings', JSON.stringify(afterhoursSettings)); }
    catch (e) { /* storage can be blocked; the pick still applies to this page */ }
}

// Load voices from the JSON files and populate the dropdown. Paths are
// RELATIVE: the app is served from /apps/afterhours/, not the site root.
async function loadVoices() {
    const voiceSelect = document.getElementById('voiceSelect');
    if (!voiceSelect) return;

    const VENDORS = [
        { file: 'inworld_voices.json',    label: 'Inworld' },
        { file: 'elevenlabs_voices.json', label: 'ElevenLabs' },
    ];

    try {
        const lists = await Promise.all(VENDORS.map(async (v) => {
            try { return await (await fetch(v.file)).json(); }
            catch (e) { return []; }   // a missing vendor file just skips that group
        }));

        voiceSelect.innerHTML = '';
        let total = 0;
        let firstVoiceId = null;
        let hasDefaultVoice = false;

        VENDORS.forEach((v, i) => {
            const voices = Array.isArray(lists[i]) ? lists[i] : [];
            if (!voices.length) return;
            const group = document.createElement('optgroup');
            group.label = v.label;
            voices.forEach(voice => {
                const option = document.createElement('option');
                option.value = voice.voiceId;
                option.textContent = voice.displayName;
                option.title = voice.description || '';
                group.appendChild(option);
                if (!firstVoiceId) firstVoiceId = voice.voiceId;
                if (voice.voiceId === DEFAULT_VOICE_ID) hasDefaultVoice = true;
            });
            voiceSelect.appendChild(group);
            total += voices.length;
        });

        if (!total) throw new Error('no vendor voice list could be loaded');

        const fallbackVoiceId = hasDefaultVoice ? DEFAULT_VOICE_ID : firstVoiceId;
        if (!afterhoursSettings.voiceSelection) {
            afterhoursSettings.voiceSelection = fallbackVoiceId;
        }
        voiceSelect.value = afterhoursSettings.voiceSelection;
        // A saved voice that is no longer offered leaves the select blank
        // (selectedIndex -1); fall back to a live voice instead of sending it.
        if (voiceSelect.selectedIndex < 0 && fallbackVoiceId) {
            console.warn(`Saved voice '${afterhoursSettings.voiceSelection}' is no longer available - falling back to ${fallbackVoiceId}`);
            afterhoursSettings.voiceSelection = fallbackVoiceId;
            voiceSelect.value = fallbackVoiceId;
            saveSettings();
        }

        voiceSelect.addEventListener('change', (e) => {
            afterhoursSettings.voiceSelection = e.target.value;
            saveSettings();
            logEvent('system', `Voice set to ${e.target.selectedOptions[0]?.textContent || e.target.value} (next call)`);
        });
    } catch (error) {
        console.error('Failed to load voices:', error);
        voiceSelect.innerHTML = '';
        const option = document.createElement('option');
        option.value = DEFAULT_VOICE_ID;
        option.textContent = 'Adam (Default)';
        voiceSelect.appendChild(option);
        afterhoursSettings.voiceSelection = DEFAULT_VOICE_ID;
    }
}


// -------------------------------------------------------------------------------
// DOM Element References
// -------------------------------------------------------------------------------

const videoContainer = document.getElementById('video-container');
const connectBtn = document.getElementById('connect-btn');
const disconnectBtn = document.getElementById('disconnect-btn');
const statusEl = document.getElementById('status');
const eventLogEl = document.getElementById('event-log');
const requestsContainer = document.getElementById('requests-container');
const emergencyCountEl = document.getElementById('emergency-count');
const totalCountEl = document.getElementById('total-count');


// -------------------------------------------------------------------------------
// v4 helpers
// -------------------------------------------------------------------------------

function track(sub) {
    if (sub) subscriptions.push(sub);
    return sub;
}

function streamSignature(stream) {
    return stream.getTracks().map(t => t.kind + ':' + t.id).sort().join(',');
}

// Token + destination from the showcase. Tolerates the tuple-return array
// shape and fails loudly on a bad payload. The voice is NOT sent here.
async function fetchGuestToken() {
    const resp = await fetch('/api/token/afterhours');
    let data = await resp.json();
    if (Array.isArray(data)) data = data[0] || {};
    if (!resp.ok || data.error) throw new Error(data.error || `HTTP ${resp.status}`);
    if (!data.token || !data.address) throw new Error('Token response missing token/address');
    return data;
}

// Gate the dial on the client connecting (isConnected$ replays; it never
// errors on bad credentials, hence the timeout).
function waitForConnected(swClient, timeoutMs) {
    return new Promise((resolve, reject) => {
        let settled = false;
        let sub = null;
        const timer = setTimeout(() => {
            if (settled) return;
            settled = true;
            if (sub) { try { sub.unsubscribe(); } catch (e) {} }
            reject(new Error('Timed out waiting for SignalWire connection'));
        }, timeoutMs);
        sub = swClient.isConnected$.subscribe(connected => {
            if (connected && !settled) {
                settled = true;
                clearTimeout(timer);
                setTimeout(() => { if (sub) { try { sub.unsubscribe(); } catch (e) {} } }, 0);
                resolve();
            }
        });
    });
}

// Render the remote (Sigmond avatar) stream ourselves: rc builds have no
// render-target option. Left UNMUTED, it carries the agent's audio. Re-attach when the
// track set changes (the SDK re-emits the same MediaStream as tracks arrive).
function attachRemoteStream(stream) {
    if (!stream || !videoContainer) return;

    if (!remoteVideoEl) {
        remoteVideoEl = document.createElement('video');
        remoteVideoEl.autoplay = true;
        remoteVideoEl.playsInline = true;
        remoteVideoEl.setAttribute('playsinline', '');
        videoContainer.appendChild(remoteVideoEl);
    }

    const sig = streamSignature(stream);
    if (sig !== lastRemoteSig) {
        lastRemoteSig = sig;
        remoteVideoEl.srcObject = stream;
        remoteVideoEl.play().catch(e => console.log('Remote video play blocked:', e.message));
    }
    if (stream.getVideoTracks().length) {
        const placeholder = videoContainer.querySelector('.placeholder');
        if (placeholder) placeholder.style.display = 'none';
    }
}


// -------------------------------------------------------------------------------
// Connection Functions (v4)
// -------------------------------------------------------------------------------

async function connect() {
    if (isConnected || isConnecting) {
        logEvent('system', 'Already connected');
        return;
    }
    isConnecting = true;
    connectBtn.disabled = true;

    // Reset per-connection state
    teardownDone = false;
    subscriptions = [];
    remoteVideoEl = null;
    lastRemoteSig = '';

    updateStatus('connecting', 'Getting token...');
    logEvent('system', 'Fetching authentication token...');

    try {
        const tokenData = await fetchGuestToken();
        currentToken = tokenData.token;
        currentDestination = tokenData.address;

        logEvent('system', `Token received, destination: ${currentDestination}`);
        updateStatus('connecting', 'Initializing client...');

        // Read the namespace at click time, so the class is /apps/_bridge.js's
        // subclass (stale-session clear, user_event forwarding to the shell).
        const SW = window.SignalWire;
        if (!SW || typeof SW.SignalWire !== 'function') {
            throw new Error('SignalWire v4 SDK not loaded');
        }

        // v4: the constructor auto-connects; guest token via StaticCredentialProvider.
        client = new SW.SignalWire(new SW.StaticCredentialProvider({ token: currentToken }));

        if (client.errors$) track(client.errors$.subscribe(e => { if (e) logEvent('error', `SDK error: ${e.message || e}`); }));
        if (client.warnings$) track(client.warnings$.subscribe(w => { if (w) console.warn('SDK warning:', w.code, w.message); }));

        await waitForConnected(client, 15000);
        logEvent('system', 'Client initialized');

        updateStatus('connecting', 'Dialing agent...');

        const voice = afterhoursSettings.voiceSelection || DEFAULT_VOICE_ID;

        // Address first, options second. No vision on this agent: no camera,
        // receive-only avatar video (rc defaults receiveVideo to false, which
        // renders black).
        call = await client.dial(currentDestination, {
            audio: {
                echoCancellation: true,
                noiseSuppression: true,
                // Off, like every other showcase dial site: AGC rides the
                // level mid-sentence and the ASR pipeline reads that
                // variation as word boundaries.
                autoGainControl: false
            },
            video: false,
            receiveAudio: true,
            receiveVideo: true,
            userVariables: {
                userName: 'Web Client',
                interface: 'web-ui',
                timestamp: new Date().toISOString(),
                // Read by AfterHoursAgent._per_call_voice, which checks it
                // against the same voice lists this dropdown is built from.
                voice: afterhoursSettings.voiceSelection || DEFAULT_VOICE_ID
            }
        });

        logEvent('system', `Call initiated (voice: ${voice}), waiting for connection...`);
        // A wedged call can still be hung up.
        disconnectBtn.disabled = false;

        // Remote avatar video + audio
        track(call.remoteStream$.subscribe(stream => attachRemoteStream(stream)));

        // user_event frames carry the event body in .params
        track(call.subscribe('user_event').subscribe(evt => {
            const params = (evt && evt.params) ? evt.params : evt;
            handleUserEvent(params);
        }));

        // Call lifecycle
        track(call.status$.subscribe({
            next: (status) => {
                console.log('call.status:', status);
                if (status === 'connected') {
                    onConnected();
                } else if (status === 'disconnected' || status === 'failed' || status === 'destroyed') {
                    logEvent('system', 'Disconnected from agent');
                    handleDisconnect();
                }
            },
            complete: () => handleDisconnect()
        }));

    } catch (error) {
        console.error('Connection error:', error);
        logEvent('error', `Connection failed: ${error.message}`);
        handleDisconnect();
        updateStatus('error', 'Connection failed');
    }
}


function onConnected() {
    if (isConnected) return;
    logEvent('system', 'Connected to Wire Heating and Air');
    updateStatus('connected', 'Connected');
    isConnecting = false;
    isConnected = true;
    updateButtons();
}


async function disconnect() {
    if (!isConnected && !call) {
        logEvent('system', 'Not connected');
        return;
    }

    logEvent('system', 'Disconnecting...');
    updateStatus('disconnecting', 'Disconnecting...');

    try {
        if (call) {
            await call.hangup();
        }
    } catch (error) {
        console.error('Disconnect error:', error);
    }

    handleDisconnect();
}


function handleDisconnect() {
    if (teardownDone) return;
    teardownDone = true;

    // Unsubscribe every tracked RxJS subscription
    subscriptions.forEach(s => { try { s.unsubscribe(); } catch (e) {} });
    subscriptions = [];

    if (client) {
        try { client.disconnect(); } catch (e) {}
        client = null;
    }
    call = null;
    isConnected = false;
    isConnecting = false;
    if (remoteVideoEl) {
        remoteVideoEl.srcObject = null;
        remoteVideoEl = null;
    }
    lastRemoteSig = '';

    videoContainer.innerHTML = `
        <div class="placeholder">
            <div class="placeholder-content">
                <div class="placeholder-icon">HVAC</div>
                <p>Click Connect to speak with our after-hours service</p>
            </div>
        </div>
    `;

    updateStatus('disconnected', 'Disconnected');
    updateButtons();
}


// -------------------------------------------------------------------------------
// User Event Handling
// -------------------------------------------------------------------------------

function handleUserEvent(params) {
    console.log('Processing user event:', params);

    let eventData = params;
    if (params && params.params) {
        eventData = params.params;
    }
    if (params && params.event) {
        eventData = params.event;
    }

    if (!eventData || typeof eventData.type !== 'string') {
        console.log('Skipping non-application event:', params);
        return;
    }

    const internalTypes = ['room.joined', 'room.left', 'member.joined', 'member.left', 'playback.started', 'playback.ended'];
    if (internalTypes.includes(eventData.type)) {
        console.log('Skipping internal event type:', eventData.type);
        return;
    }

    const eventType = eventData.type;

    switch (eventType) {
        case 'request_submitted':
            const req = eventData.request;
            const urgency = req.is_emergency ? 'EMERGENCY' : 'Service';
            const issueType = req.issue_type === 'ac_repair' ? 'AC' : 'Heating';
            logEvent('request', `New ${urgency} ${issueType} request: ${req.customer_name} at ${req.service_address}`);
            refreshRequests();
            break;

        default:
            console.log('Unknown event type:', eventType, eventData);
            logEvent('event', `Event: ${eventType}`);
    }
}


// -------------------------------------------------------------------------------
// Service Requests Display
// -------------------------------------------------------------------------------

async function refreshRequests() {
    try {
        const resp = await fetch('/api/experiences/afterhours/requests');
        const data = await resp.json();

        displayRequests(data.requests);
        updateStats(data);
    } catch (error) {
        console.error('Failed to fetch requests:', error);
        logEvent('error', 'Failed to fetch service requests');
    }
}


function displayRequests(requests) {
    const container = requestsContainer;

    if (!requests || requests.length === 0) {
        container.innerHTML = `
            <div class="no-requests">
                <p>No service requests yet.</p>
                <p class="hint">Connect to submit an after-hours service request.</p>
            </div>
        `;
        return;
    }

    let html = '';
    for (const req of requests) {
        const issueType = req.issue_type === 'ac_repair' ? 'AC Repair' : 'Heating Repair';
        const urgencyClass = req.is_emergency ? 'emergency' : '';
        const urgencyBadge = req.is_emergency ? '<span class="badge emergency">EMERGENCY</span>' : '<span class="badge">Service Request</span>';
        const ownershipText = req.ownership === 'rent' ? 'Renter' : 'Owner';
        const timeAgo = formatTimeAgo(req.created_at);

        html += `
            <div class="request-card ${urgencyClass}">
                <div class="request-header">
                    <div class="request-type">${issueType}</div>
                    ${urgencyBadge}
                </div>
                <div class="request-details">
                    <div class="request-customer">${escapeHtml(req.customer_name)}</div>
                    <div class="request-address">${escapeHtml(req.service_address)}</div>
                    <div class="request-meta">
                        <span class="request-phone">${escapeHtml(req.callback_primary)}</span>
                        <span class="request-ownership">${ownershipText}</span>
                    </div>
                    ${req.unit_info ? `<div class="request-unit">Unit: ${escapeHtml(req.unit_info)}</div>` : ''}
                    <div class="request-issue">${escapeHtml(req.issue_description)}</div>
                </div>
                <div class="request-footer">
                    <span class="request-id">${req.id}</span>
                    <span class="request-time">${timeAgo}</span>
                </div>
            </div>
        `;
    }

    container.innerHTML = html;
}


function updateStats(data) {
    emergencyCountEl.textContent = data.emergency_count || 0;
    totalCountEl.textContent = data.total_count || 0;
}


// -------------------------------------------------------------------------------
// UI Helper Functions
// -------------------------------------------------------------------------------

function updateStatus(state, text) {
    statusEl.className = `status ${state}`;
    statusEl.querySelector('.status-text').textContent = text;
}


function updateButtons() {
    connectBtn.disabled = isConnected;
    disconnectBtn.disabled = !isConnected;
}


function logEvent(type, message) {
    const entry = document.createElement('div');
    entry.className = `log-entry ${type}`;

    const timestamp = new Date().toLocaleTimeString();
    entry.innerHTML = `<span class="log-time">${timestamp}</span> ${escapeHtml(message)}`;

    eventLogEl.appendChild(entry);
    eventLogEl.scrollTop = eventLogEl.scrollHeight;

    // Keep only last 50 entries
    while (eventLogEl.children.length > 50) {
        eventLogEl.removeChild(eventLogEl.firstChild);
    }
}


function formatTimeAgo(dateStr) {
    const date = new Date(dateStr);
    const now = new Date();
    const seconds = Math.floor((now - date) / 1000);

    if (seconds < 60) return 'Just now';
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
    return date.toLocaleDateString();
}


function escapeHtml(text) {
    if (!text) return '';
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}


// -------------------------------------------------------------------------------
// Config Loading
// -------------------------------------------------------------------------------

async function loadConfig() {
    try {
        const resp = await fetch('/api/experiences/afterhours/config');
        const config = await resp.json();

        if (config.phone_number) {
            const phoneDisplay = document.getElementById('phone-display');
            phoneDisplay.innerHTML = `Call us: <a href="tel:${config.phone_number}">${config.phone_number}</a>`;
            phoneDisplay.style.display = 'block';
        }
    } catch (error) {
        console.error('Failed to load config:', error);
    }
}


// -------------------------------------------------------------------------------
// Initialization
// -------------------------------------------------------------------------------

logEvent('system', 'Wire Heating and Air loaded');
logEvent('system', 'Ready to connect');

// Load voices, config and requests on page load
loadVoices();
loadConfig();
refreshRequests();


// -------------------------------------------------------------------------------
// Theme picker (per browser)
// -------------------------------------------------------------------------------
// The saved theme is applied pre-paint by an inline script in index.html; this
// syncs the dropdown and handles changes. 'showcase' is the original look of
// this app and the default; 'classic' and 'signalwire' are upstream's themes.
(function setupThemePicker() {
    // Must match the pre-paint script in index.html.
    const DEFAULT_THEME = 'showcase';
    const themeSelect = document.getElementById('themeSelect');
    if (!themeSelect) return;

    const known = Array.from(themeSelect.options).map((o) => o.value);
    let saved = DEFAULT_THEME;
    try { saved = localStorage.getItem('afterhoursTheme') || DEFAULT_THEME; } catch (e) {}
    if (!known.includes(saved)) saved = DEFAULT_THEME;
    document.documentElement.setAttribute('data-theme', saved);
    themeSelect.value = saved;

    themeSelect.addEventListener('change', (e) => {
        const t = known.includes(e.target.value) ? e.target.value : DEFAULT_THEME;
        document.documentElement.setAttribute('data-theme', t);
        try {
            if (t === DEFAULT_THEME) localStorage.removeItem('afterhoursTheme');
            else localStorage.setItem('afterhoursTheme', t);
        } catch (err) { /* storage blocked: the theme still applies to this page */ }
    });
})();
