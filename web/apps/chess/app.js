// SignalWire Chess — web client.
// Ported from signalwire-demos/chess web/app.js (reviewed at c36cd07).
// Board state is authoritative on the server (python-chess + Stockfish). Both
// the voice path (the agent's make_move) and this board (POST .../move) mutate
// it, and the server pushes board_update user_events so voice moves show here.
//
// tryit adaptations:
//  * Token and address come from /api/token/chess; the board API lives under
//    /api/experiences/chess/ (upstream served it at the site root). Upstream's
//    own token route, build footer and recording toggle are not ported (the
//    showcase does not record calls).
//  * @signalwire/js 4.0.0-rc.5 from the pinned CDN tag (loaded by index.html),
//    built at click time with StaticCredentialProvider; dial(address, options),
//    AGC off at capture, receive-only avatar video (no camera prompt).
//  * The game is created at Connect, not on page load: before that the board
//    is a local preview. Its id rides the dial as userVariables.game_id, which
//    is how the agent finds THIS visitor's board (and no one else's).
//  * Sigmond's voice is picked per browser (localStorage) and sent as
//    userVariables.voice on each dial; the agent checks it against the same
//    lists this dropdown is built from. Nothing is stored server-side.
//  * Text from the server or the visitor is escaped before it reaches
//    innerHTML (this page is same-origin with the gallery shell).

const API = '/api/experiences/chess';
const DEFAULT_VOICE_ID = 'elevenlabs.adam';
const VOICE_FILES = [
  { file: 'inworld_voices.json', label: 'Inworld' },
  { file: 'elevenlabs_voices.json', label: 'ElevenLabs' },
];
// Same rule the server applies (experiences/chess/leaderboard.py clean_name).
const NAME_RE = /^[\p{L}\p{N}\p{Mn} .'_-]{0,32}$/u;

// AGC must be off AT CAPTURE, like every other showcase dial site: AGC rides
// the level mid-sentence, which the ASR pipeline reads as word boundaries.
const VOICE_AI_AUDIO = { echoCancellation: true, noiseSuppression: false, autoGainControl: false };

// ---- state ----
let client = null, call = null;
let subscriptions = [];
let gameId = null;
let board = null;          // last board_update payload
let selected = null;       // selected square (algebraic) awaiting a target
let isMuted = false, teardownDone = true, busy = false;
let mode = (localStorage.getItem('chessMode') === 'learn') ? 'learn' : 'game';  // 'game' | 'learn'
let selectedVoice = localStorage.getItem('chessVoice') || '';  // Sigmond's TTS voice (applied at Connect)

// U+FE0E (text variation selector) forces monochrome TEXT rendering — without it,
// mobile browsers (iOS/Android) draw these as emoji, which resize squares and can
// degrade to look-alike glyphs. We color them white/black via CSS instead.
const GLYPH = { p:'♟︎', n:'♞︎', b:'♝︎', r:'♜︎', q:'♛︎', k:'♚︎' };

// ---- dom ----
const $ = id => document.getElementById(id);
const boardEl = $('board');
const filesTop = $('files-top'), filesBottom = $('files-bottom'), ranksLeft = $('ranks-left'), ranksRight = $('ranks-right');
const trayTop = $('tray-top'), trayBottom = $('tray-bottom');
const connEl = $('conn'), turnEl = $('turn'), levelEl = $('level'), matEl = $('material');
const historyEl = $('history'), logEl = $('log'), bannerEl = $('banner');
const reconnectBanner = $('reconnectBanner'), reconnectText = $('reconnectText');
const connectBtn = $('connectBtn'), hangupBtn = $('hangupBtn'), muteBtn = $('muteBtn');
const newBtn = $('newBtn'), resignBtn = $('resignBtn');
const difficultySel = $('difficulty'), colorSel = $('color');
const modeToggle = $('modeToggle'), modeHint = $('modeHint');
const voiceSel = $('voiceSelect');
const evalbar = $('evalbar'), evalfill = $('evalfill'), arrows = $('arrows'), evalChip = $('evalChip'), evalVal = $('evalVal');
const connChip = $('connChip');
const nameChip = $('nameChip'), nameLabel = $('nameLabel'), nameAvatar = $('nameAvatar');
const nameDialog = $('nameDialog'), nameInput = $('nameInput'), nameSave = $('nameSave'), nameSkip = $('nameSkip');
const nameHelp = $('nameHelp');
const NAME_HELP = nameHelp ? nameHelp.textContent : '';

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function logEvent(msg, data) {
  const t = new Date().toLocaleTimeString();
  const line = document.createElement('div');
  line.innerHTML = `<span class="t">${escapeHtml(t)}</span> ${escapeHtml(msg)}` +
    (data ? ` <span style="opacity:.7">${escapeHtml(JSON.stringify(data))}</span>` : '');
  logEl.prepend(line);
  while (logEl.childNodes.length > 200) logEl.removeChild(logEl.lastChild);
}

// ---- player name (persisted locally; goes on the leaderboard) ----
function getPlayerName() {
  const n = (localStorage.getItem('chessPlayerName') || '').trim();
  return NAME_RE.test(n) ? n : '';
}
function setPlayerName(n) {
  n = (n || '').trim().replace(/\s+/g, ' ');
  if (n) localStorage.setItem('chessPlayerName', n); else localStorage.removeItem('chessPlayerName');
  refreshNameChip();
}
function refreshNameChip() {
  const stored = getPlayerName(), shown = stored || 'Guest';
  nameLabel.textContent = shown;
  nameAvatar.textContent = (stored ? stored[0] : '?').toUpperCase();
}
function openNameDialog() {
  nameInput.value = getPlayerName();
  if (nameHelp) { nameHelp.textContent = NAME_HELP; nameHelp.classList.remove('err'); }
  nameDialog.classList.add('show');
  setTimeout(() => nameInput.focus(), 60);
}
function closeNameDialog() { nameDialog.classList.remove('show'); }
// Attach the current name to the live game on the server so it attributes on the
// leaderboard (the game may exist before the name does).
async function attributeGame() {
  if (!gameId) return;
  try {
    await api(`${API}/rename?game_id=${encodeURIComponent(gameId)}&player_name=${encodeURIComponent(getPlayerName())}`, { method: 'POST' });
  } catch (e) { logEvent('rename failed', { error: e.message }); }
}
function saveNameFromDialog() {
  const n = (nameInput.value || '').trim().replace(/\s+/g, ' ');
  if (!NAME_RE.test(n)) {
    if (nameHelp) {
      nameHelp.textContent = "Names can use letters, numbers, spaces and . ' - _ (up to 32 characters).";
      nameHelp.classList.add('err');
    }
    return;
  }
  setPlayerName(n);
  closeNameDialog();
  attributeGame();
}

// ---- REST API ----
async function api(path, opts) {
  const r = await fetch(path, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
}
let newGameSeq = 0;
async function newGame() {
  const seq = ++newGameSeq;   // guards against a slower earlier new-game clobbering a newer one
  const difficulty = difficultySel.value, player_color = colorSel.value;
  const qs = new URLSearchParams({ difficulty, player_color, player_name: getPlayerName(), mode });
  // Start over under the same id, so a live call stays on this board.
  if (gameId) qs.set('game_id', gameId);
  const j = await api(`${API}/new?${qs.toString()}`, { method: 'POST' });
  if (seq !== newGameSeq) return;   // a newer newGame() started; discard this stale result
  gameId = j.game_id;
  selected = null;
  logEvent('New game', { difficulty, player_color });
  if (j.message) logEvent(j.message);
  renderBoard(j.board);
}
async function sendMove(uci) {
  if (!gameId) return;
  busy = true;
  try {
    const j = await api(`${API}/move?game_id=${encodeURIComponent(gameId)}&move=${encodeURIComponent(uci)}`, { method: 'POST' });
    if (!j.ok) { logEvent('Not played', { move: uci, why: j.message }); }
    // Clear busy BEFORE rendering so the new position renders interactive (clickable).
    // The server records the click + Sigmond's reply and pushes it to the call;
    // the check_board_moves poll covers it if that push fails.
    busy = false;
    renderBoard(j.board);
  } catch (e) {
    busy = false;
    logEvent('Move error', { error: e.message });
    if (board) renderBoard(board);   // re-enable the board so a transient error doesn't lock it
  }
}

// A local starting position to show before a game exists (nothing is created
// on the server until Connect).
function previewBoard() {
  return {
    fen: 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1',
    last_move: null, turn: 'white', legal_moves: [], status: 'playing', in_check: false,
    game_over: false, result: null, captured_by_white: [], captured_by_black: [],
    material: 0, history: [], player_color: colorSel.value, difficulty: difficultySel.value,
    preview: true,
  };
}

// ---- board rendering ----
function fenToBoard(fen) {
  // rows[0..7] where row 0 = rank 8, each row[0..7] file a..h; value = piece char or null
  const rows = [];
  fen.split(' ')[0].split('/').forEach(rankStr => {
    const row = [];
    for (const ch of rankStr) {
      if (/\d/.test(ch)) { for (let i = 0; i < +ch; i++) row.push(null); }
      else row.push(ch);
    }
    rows.push(row);
  });
  return rows;
}
function sqName(fileIdx, rankFromTop) { // rankFromTop 0=rank8 ... 7=rank1 (board array order)
  return 'abcdefgh'[fileIdx] + (8 - rankFromTop);
}
function fmtMaterial(m) {
  if (!m) return 'even';
  return m > 0 ? `White +${m}` : `Black +${-m}`;
}

function renderBoard(p) {
  if (!p) return;
  board = p;
  const flip = (p.player_color === 'black');

  // status
  const yourTurn = (p.turn === p.player_color);
  const me = getPlayerName() || 'You';
  turnEl.textContent = p.preview ? '—' : (p.game_over ? 'game over' : `${p.turn} · ${yourTurn ? me : 'Sigmond'}`);
  levelEl.textContent = p.difficulty;
  matEl.textContent = fmtMaterial(p.material);

  // captured trays: opponent's losses on the far side, yours near you
  const myCaps = (p.player_color === 'white') ? p.captured_by_white : p.captured_by_black;
  const oppCaps = (p.player_color === 'white') ? p.captured_by_black : p.captured_by_white;
  renderTray(trayTop, oppCaps);
  renderTray(trayBottom, myCaps);

  // find king-in-check square
  let checkSq = null;
  if (p.in_check && !p.game_over) {
    const rows = fenToBoard(p.fen);
    const kc = (p.turn === 'white') ? 'K' : 'k';
    for (let r = 0; r < 8; r++) for (let f = 0; f < 8; f++) if (rows[r][f] === kc) checkSq = sqName(f, r);
  }

  // legal targets for the selected square
  const targets = new Set();
  if (selected) for (const uci of (p.legal_moves || [])) if (uci.slice(0, 2) === selected) targets.add(uci.slice(2, 4));

  const rows = fenToBoard(p.fen);
  const lastFrom = p.last_move ? p.last_move.slice(0, 2) : null;
  const lastTo = p.last_move ? p.last_move.slice(2, 4) : null;

  boardEl.innerHTML = '';
  const order = flip ? [...Array(8).keys()].reverse() : [...Array(8).keys()];
  const fileOrder = flip ? [...Array(8).keys()].reverse() : [...Array(8).keys()];

  // coordinate labels in the frame gutter (files top+bottom, ranks left+right)
  const filesArr = flip ? [...'hgfedcba'] : [...'abcdefgh'];
  const ranksArr = flip ? [1,2,3,4,5,6,7,8] : [8,7,6,5,4,3,2,1];
  const spans = arr => arr.map(v => `<span>${v}</span>`).join('');
  filesTop.innerHTML = filesBottom.innerHTML = spans(filesArr);
  ranksLeft.innerHTML = ranksRight.innerHTML = spans(ranksArr);

  for (const r of order) {
    for (const f of fileOrder) {
      const name = sqName(f, r);
      const piece = rows[r][f];
      const light = (r + f) % 2 === 0;
      const sq = document.createElement('div');
      sq.className = 'sq ' + (light ? 'light' : 'dark');
      sq.dataset.sq = name;
      if (name === lastFrom || name === lastTo) sq.classList.add('last');
      if (name === checkSq) sq.classList.add('check');
      if (name === selected) sq.classList.add('sel');

      if (piece) {
        const isWhite = piece === piece.toUpperCase();
        const pc = document.createElement('span');
        pc.className = 'pc ' + (isWhite ? 'w' : 'b');
        pc.textContent = GLYPH[piece.toLowerCase()] || '';
        sq.appendChild(pc);
      }
      if (targets.has(name)) {
        const marker = document.createElement('span');
        marker.className = piece ? 'ring' : 'dot';
        sq.appendChild(marker);
      }

      // Interactivity depends only on it being your turn in a live call — NOT on `busy`.
      // `busy` (an in-flight move) is enforced in onSquareClick instead, so a render that
      // happens mid-move can never leave the board permanently locked.
      const myPieceHere = piece && ((p.player_color === 'white') === (piece === piece.toUpperCase()));
      const canInteract = call && gameId && !p.preview && yourTurn && !p.game_over;
      if (canInteract && (myPieceHere || targets.has(name))) {
        sq.classList.add('playable');
        sq.addEventListener('click', () => onSquareClick(name, piece));
      }
      boardEl.appendChild(sq);
    }
  }

  renderHistory(p.history || []);

  // banner (textContent only)
  if (p.game_over) {
    let txt = 'Game over.';
    if (p.status === 'checkmate') txt = '♚ Checkmate!';
    else if (p.status === 'stalemate') txt = 'Stalemate — draw.';
    else if (p.status === 'resigned') txt = 'You resigned.';
    else if (p.status && p.status.startsWith('draw')) txt = 'Draw.';
    if (p.result) txt += `  (${p.result})`;
    bannerEl.textContent = txt + '  —  press New game for a rematch.';
    bannerEl.classList.add('show');
  } else if (p.status === 'check') {
    bannerEl.textContent = 'Check!';
    bannerEl.classList.add('show');
  } else {
    bannerEl.classList.remove('show');
  }

  newBtn.disabled = !gameId;
  resignBtn.disabled = !gameId || p.game_over || !!p.preview;

  playMoveGif(p);
  updateAnalysis(p);   // learn-mode eval bar + best-move arrow (no-op in game mode)
}

// ---- Learn-mode eval bar + best-move arrow (fed by .../analysis) ----
let analysisSeq = 0;
function sqToXY(sq, flip) {            // 'e2' -> [x,y] in the board's 0..8 space
  const f = sq.charCodeAt(0) - 97, r = parseInt(sq[1], 10);
  const col = flip ? 7 - f : f;
  const rowFromTop = flip ? r - 1 : 8 - r;
  return [col + 0.5, rowFromTop + 0.5];
}
function clearArrow() { arrows.innerHTML = ''; }
function drawArrow(from, to) {
  const [x1, y1] = from, [x2, y2] = to;
  const dx = x2 - x1, dy = y2 - y1, len = Math.hypot(dx, dy) || 1, ux = dx / len, uy = dy / len;
  const head = 0.6, w = 0.34;
  const bx = x2 - ux * head, by = y2 - uy * head, px = -uy * w, py = ux * w;
  const n = v => Number(v).toFixed(3);   // numbers only reach the SVG markup
  arrows.innerHTML =
    `<line x1="${n(x1)}" y1="${n(y1)}" x2="${n(bx)}" y2="${n(by)}"></line>` +
    `<polygon class="ah" points="${n(x2)},${n(y2)} ${n(bx + px)},${n(by + py)} ${n(bx - px)},${n(by - py)}"></polygon>`;
}
function hideAnalysis() { evalbar.style.display = 'none'; evalChip.style.display = 'none'; clearArrow(); }
const UCI_RE = /^[a-h][1-8][a-h][1-8][qrbn]?$/;
async function updateAnalysis(p) {
  if (mode !== 'learn' || !gameId || p.preview) { hideAnalysis(); return; }
  const seq = ++analysisSeq;
  evalbar.style.display = 'block';
  let a;
  try { a = await api(`${API}/analysis?game_id=${encodeURIComponent(gameId)}`); }
  catch (e) { return; }
  if (seq !== analysisSeq || !a || a.error) return;   // superseded, or no engine right now
  // eval -> White's share of the bar (0..100) via a soft sigmoid
  let whitePct = 50, label = '—';
  if (a.mate != null) { whitePct = a.mate > 0 ? 100 : 0; label = (a.mate > 0 ? 'M' : '-M') + Math.abs(a.mate); }
  else if (a.cp != null) { whitePct = 50 + 50 * (2 / (1 + Math.exp(-0.004 * a.cp)) - 1); label = (a.cp >= 0 ? '+' : '') + (a.cp / 100).toFixed(1); }
  // orient the bar to the board: the player's colour sits at the bottom
  const flip = (p.player_color === 'black');
  if (!flip) { evalbar.style.background = '#26303b'; evalfill.style.background = '#eef2f8'; evalfill.style.height = whitePct + '%'; }
  else { evalbar.style.background = '#eef2f8'; evalfill.style.background = '#26303b'; evalfill.style.height = (100 - whitePct) + '%'; }
  evalChip.style.display = '';
  evalVal.textContent = label;
  // best-move arrow: only when it's the player's turn (so we're advising them)
  const yourTurn = (a.turn === p.player_color);
  if (a.best_move && UCI_RE.test(a.best_move) && yourTurn && !a.game_over && !p.game_over)
    drawArrow(sqToXY(a.best_move.slice(0, 2), flip), sqToXY(a.best_move.slice(2, 4), flip));
  else clearArrow();
}

// ---- per-move animated GIF overlay (server-rendered; fades back to avatar) ----
let lastGifId = null, gifEl = null, gifTimer = null;
const GIF_ID_RE = /^[0-9a-f]{24}$/;
function playMoveGif(p) {
  if (!p || !p.gif_id || !GIF_ID_RE.test(p.gif_id) || p.gif_id === lastGifId) return;
  lastGifId = p.gif_id;
  const c = $('video-container');
  if (!c) return;
  c.style.display = 'block';                 // reveal even if the avatar has no video yet
  if (!gifEl) {
    gifEl = document.createElement('img');
    gifEl.className = 'move-gif';
    gifEl.alt = 'move animation';
    c.appendChild(gifEl);
  }
  gifEl.src = `${API}/gif/${p.gif_id}`;      // unique id per move -> plays from frame 0
  gifEl.classList.add('show');
  if (gifTimer) clearTimeout(gifTimer);
  gifTimer = setTimeout(() => gifEl && gifEl.classList.remove('show'), 2600);
}

function renderTray(el, caps) {
  el.innerHTML = '<span class="lbl">Captured</span>';
  (caps || []).forEach(sym => {
    const s = document.createElement('span');
    const isWhite = sym === sym.toUpperCase();
    s.className = 'cap ' + (isWhite ? 'w' : 'b');
    s.textContent = GLYPH[String(sym).toLowerCase()] || '';
    el.appendChild(s);
  });
}

function renderHistory(hist) {
  if (!hist.length) { historyEl.innerHTML = '<span class="hint">No moves yet.</span>'; return; }
  let html = '';
  for (let i = 0; i < hist.length; i += 2) {
    const n = i / 2 + 1;
    const w = hist[i] || '', b = hist[i + 1] || '';
    html += `<div class="row"><span class="mv">${n}.</span>${escapeHtml(w)} ${escapeHtml(b)}</div>`;
  }
  historyEl.innerHTML = html;
  historyEl.scrollTop = historyEl.scrollHeight;
}

// ---- interaction ----
function onSquareClick(name, piece) {
  if (!board || board.game_over || busy) return;
  const myPieceHere = piece && ((board.player_color === 'white') === (piece === piece.toUpperCase()));

  if (selected && selected !== name) {
    const base = selected + name;
    const promo = (board.legal_moves || []).filter(u => u.startsWith(base));
    if (promo.length) {
      let uci = base;
      if (promo.some(u => u.length === 5)) {
        // promotion — default queen, offer choice
        const pick = (prompt('Promote to (q, r, b, n)?', 'q') || 'q').toLowerCase();
        uci = base + (['q', 'r', 'b', 'n'].includes(pick) ? pick : 'q');
      }
      selected = null;
      sendMove(uci);
      return;
    }
  }
  // (re)select own piece
  if (myPieceHere) { selected = (selected === name) ? null : name; renderBoard(board); }
  else { selected = null; renderBoard(board); }
}

// ---- SignalWire connection ----
async function fetchGuestToken() {
  const r = await fetch('/api/token/chess');
  let data = await r.json().catch(() => ({}));
  if (Array.isArray(data)) data = data[0] || {};          // legacy [{...}, 500] shape
  if (!r.ok || data.error) {
    const err = data.error || (data.detail && (data.detail.error || data.detail)) || `HTTP ${r.status}`;
    throw new Error(typeof err === 'string' ? err : `HTTP ${r.status}`);
  }
  if (!data.token || !data.address) throw new Error('token response missing token/address');
  return data;
}

let intentionalEnd = false;   // user pressed Hang up, or Sigmond ended the call for real
let wasConnected = false;     // did we ever reach 'connected' this session?
let reconnectAttempts = 0;
const MAX_RECONNECT = 3;

async function connectToCall() {
  if (!teardownDone) return;   // a call is already starting or live
  teardownDone = false; intentionalEnd = false; wasConnected = false; reconnectAttempts = 0;
  try {
    connectBtn.disabled = true;
    connectBtn.innerHTML = '<span class="material-symbols-outlined">hourglass_top</span> Connecting…';
    // Start the game reflecting the chosen color/difficulty. This is where the game
    // actually begins (the engine opens if you took Black) — never before Connect.
    connEl.textContent = 'starting game';
    await newGame();
    await openCall();
  } catch (e) {
    logEvent('Connection error', { error: e.message });
    finalTeardown();
    connEl.textContent = 'failed: ' + e.message;
  }
}

// Establish (or re-establish) the client + call for the CURRENT gameId.
// Shared by the initial connect and by auto-reconnect (never creates a new game).
async function openCall() {
  connEl.textContent = 'getting token';
  // Fail fast: fetch the token BEFORE constructing the client.
  const td = await fetchGuestToken();

  const SW = window.SignalWire;
  if (!SW || typeof SW.SignalWire !== 'function') throw new Error('SignalWire SDK not loaded');

  connEl.textContent = 'connecting';
  // v4: SignalWire is a class and the constructor auto-connects. Built at click
  // time so /apps/_bridge.js (which subclasses it) can do its per-call work.
  client = new SW.SignalWire(new SW.StaticCredentialProvider({ token: td.token }));
  subscriptions.push(client.errors$.subscribe(e => logEvent('SDK error', { code: e?.code, message: e?.message })));
  subscriptions.push(client.warnings$.subscribe(w => logEvent('SDK warning', { code: w?.code })));

  // isConnected$ replays synchronously on subscribe (settle via flag, defer the
  // unsubscribe) and never errors on bad creds, so it needs a timeout.
  await new Promise((resolve, reject) => {
    let settled = false;
    const timer = setTimeout(() => { if (!settled) { settled = true; reject(new Error('connection timed out')); } }, 15000);
    const sub = client.isConnected$.subscribe(c => {
      if (c && !settled) { settled = true; clearTimeout(timer); setTimeout(() => sub.unsubscribe(), 0); resolve(); }
    });
  });

  connEl.textContent = 'dialing';
  // Address first; receive-only avatar video means no camera prompt.
  call = await client.dial(td.address, {
    audio: { ...VOICE_AI_AUDIO },
    video: false,
    receiveAudio: true,
    receiveVideo: true,
    userVariables: {
      game_id: gameId,
      player_name: getPlayerName(),
      mode: mode,
      interface: 'chess-web',
      // Read by ChessAgent's per-call config, which checks it against the
      // same voice lists this dropdown is built from.
      voice: selectedVoice || DEFAULT_VOICE_ID,
    },
  });

  subscriptions.push(call.remoteStream$.subscribe(stream => attachRemoteStream(stream)));
  subscriptions.push(call.subscribe('user_event').subscribe(evt => {
    const payload = (evt && evt.params !== undefined) ? evt.params : evt;
    const type = payload && payload.type;
    if (type === 'call_ended') intentionalEnd = true;   // agent ended -> no reconnect
    else if (type === 'board_update') {
      // A call whose game was replaced (e.g. after an idle eviction) plays on the
      // board the agent names; follow it.
      if (payload.game_id && /^[0-9a-f]{32}$/.test(payload.game_id)) gameId = payload.game_id;
      selected = null;
      renderBoard(payload);
    }
    logEvent('user_event', { type });
  }));
  subscriptions.push(call.status$.subscribe({
    next: st => {
      logEvent('call.status', { status: st });
      if (st === 'connected') {
        wasConnected = true; reconnectAttempts = 0;
        hideReconnectBanner();
        connEl.textContent = 'connected';
        connChip.classList.add('live');
        connectBtn.style.display = 'none';
        hangupBtn.style.display = 'inline-flex';
        muteBtn.style.display = 'inline-grid';
        renderBoard(board); // re-render to enable interactivity now that the call exists
      } else if (['disconnected', 'failed', 'destroyed'].includes(st)) handleDisconnect();
    },
    complete: () => handleDisconnect(),
  }));
}

// Quietly drop the current client/call (no UI reset) — used before a reconnect attempt.
function cleanupCall() {
  subscriptions.forEach(s => { try { s.unsubscribe(); } catch (_) {} });
  subscriptions = [];
  try { if (call) call.hangup(); } catch (_) {}
  try { if (client) client.disconnect(); } catch (_) {}
  call = null; client = null;
}

// Auto-reconnect after an UNEXPECTED drop — resumes the SAME game (server-side state).
function showReconnectBanner(txt) { reconnectText.textContent = txt; reconnectBanner.classList.add('show'); }
function hideReconnectBanner() { reconnectBanner.classList.remove('show'); }

async function reconnect() {
  reconnectAttempts++;
  connChip.classList.remove('live');
  connEl.textContent = `reconnecting… (${reconnectAttempts}/${MAX_RECONNECT})`;
  showReconnectBanner(`Connection lost — reconnecting… (${reconnectAttempts}/${MAX_RECONNECT})`);
  logEvent('Connection dropped — reconnecting', { attempt: reconnectAttempts });
  cleanupCall();
  try {
    await openCall();   // same gameId, no new game
  } catch (e) {
    logEvent('Reconnect attempt failed', { error: e.message });
    if (reconnectAttempts >= MAX_RECONNECT) finalTeardown();
    else setTimeout(reconnect, 1200 * reconnectAttempts);
  }
}

// On disconnect: reconnect only if it was UNEXPECTED (not Hang up, not Sigmond's
// end_call, not a failed initial connect, and within the retry budget).
function handleDisconnect() {
  if (teardownDone) return;
  if (!intentionalEnd && wasConnected && reconnectAttempts < MAX_RECONNECT) {
    wasConnected = false;
    reconnect();
    return;
  }
  finalTeardown();
}

function finalTeardown() {
  if (teardownDone) return; teardownDone = true;
  hideReconnectBanner();
  cleanupCall();
  if (remoteVideoEl) {
    if (remoteVideoEl.srcObject) { try { remoteVideoEl.srcObject.getTracks().forEach(t => t.stop()); } catch (_) {} }
    remoteVideoEl.srcObject = null;
  }
  lastSig = '';
  connEl.textContent = 'disconnected';
  connChip.classList.remove('live');
  connectBtn.style.display = 'inline-flex'; connectBtn.disabled = false;
  connectBtn.innerHTML = '<span class="material-symbols-outlined">mic</span> Connect &amp; Play';
  hangupBtn.style.display = 'none'; muteBtn.style.display = 'none';
  isMuted = false;
  muteBtn.querySelector('.material-symbols-outlined').textContent = 'mic';
  if (board) renderBoard(board);
}

// v4 renders no media for us: own <video>, re-attached when the track set changes
// (the SDK re-emits the SAME MediaStream as tracks arrive).
let remoteVideoEl = null, lastSig = '';
function attachRemoteStream(stream) {
  if (!stream) return;
  const sig = stream.getTracks().map(t => t.kind + ':' + t.id).sort().join(',');
  if (sig === lastSig && remoteVideoEl && remoteVideoEl.srcObject === stream) return;
  lastSig = sig;
  const c = $('video-container');
  if (!remoteVideoEl) {
    remoteVideoEl = document.createElement('video');
    remoteVideoEl.autoplay = true; remoteVideoEl.playsInline = true;
    // Unmuted: this element carries Sigmond's audio; Connect was a user gesture.
    c.appendChild(remoteVideoEl);
  }
  c.style.display = 'block';
  remoteVideoEl.srcObject = stream;
  remoteVideoEl.play().catch(() => {});
}

async function toggleMute() {
  try {
    if (call && call.self && typeof call.self.mute === 'function') {
      if (isMuted) await call.self.unmute(); else await call.self.mute();
      isMuted = !isMuted;
      muteBtn.querySelector('.material-symbols-outlined').textContent = isMuted ? 'mic_off' : 'mic';
      muteBtn.title = isMuted ? 'Unmute' : 'Mute';
    }
  } catch (e) { logEvent('mute failed', { error: e.message }); }
}

// ---- wire up controls ----
connectBtn.addEventListener('click', connectToCall);
hangupBtn.addEventListener('click', () => { intentionalEnd = true; finalTeardown(); });
muteBtn.addEventListener('click', toggleMute);
newBtn.addEventListener('click', () => newGame().catch(e => logEvent('new game error', { error: e.message })));
resignBtn.addEventListener('click', async () => {
  if (!gameId || !board || board.game_over) return;
  if (!confirm('Resign this game? It counts as a loss on the leaderboard.')) return;
  try {
    const j = await api(`${API}/resign?game_id=${encodeURIComponent(gameId)}`, { method: 'POST' });
    renderBoard(j.board);
    logEvent('Resigned', { result: j.board.result });
  } catch (e) { logEvent('resign error', { error: e.message }); }
});
// Color/difficulty are pre-game settings applied when you press Connect & Play
// (or New game). Changing color before then only PREVIEWS the orientation.
difficultySel.addEventListener('change', () => { levelEl.textContent = difficultySel.value; });
colorSel.addEventListener('change', () => {
  if (!call && board) { board.player_color = colorSel.value; selected = null; renderBoard(board); }
});

// ---- mode (Game | Learn) — a pre-game setting applied at Connect ----
function applyMode() {
  [...modeToggle.querySelectorAll('.seg')].forEach(b => b.classList.toggle('active', b.dataset.mode === mode));
  modeHint.textContent = (mode === 'learn')
    ? 'Sigmond coaches you: grades each of your moves and suggests better ones. Ask for a hint anytime.'
    : 'Play a normal game against Sigmond.';
}
modeToggle.addEventListener('click', e => {
  const btn = e.target.closest('.seg'); if (!btn) return;
  mode = btn.dataset.mode === 'learn' ? 'learn' : 'game';
  localStorage.setItem('chessMode', mode);
  applyMode();
  if (board) updateAnalysis(board); else if (mode !== 'learn') hideAnalysis();
});
applyMode();

// ---- voice selection (Sigmond's TTS voice) — grouped by vendor, applied at Connect ----
async function loadVoices() {
  if (!voiceSel) return;
  try {
    const lists = await Promise.all(VOICE_FILES.map(v =>
      fetch(v.file).then(r => (r.ok ? r.json() : [])).catch(() => [])));
    voiceSel.innerHTML = '';
    VOICE_FILES.forEach((v, i) => {
      const list = lists[i];
      if (!Array.isArray(list) || !list.length) return;
      const og = document.createElement('optgroup'); og.label = v.label;
      for (const voice of list) {
        if (!voice || !voice.voiceId) continue;
        const o = document.createElement('option');
        o.value = voice.voiceId; o.textContent = voice.displayName || voice.voiceId;
        if (voice.description) o.title = voice.description;
        og.appendChild(o);
      }
      voiceSel.appendChild(og);
    });
    // Restore the saved choice, else Sigmond's classic voice.
    const opts = [...voiceSel.options].map(o => o.value);
    if (selectedVoice && opts.includes(selectedVoice)) {
      voiceSel.value = selectedVoice;
    } else if (opts.includes(DEFAULT_VOICE_ID)) {
      voiceSel.value = DEFAULT_VOICE_ID; selectedVoice = DEFAULT_VOICE_ID;
    } else if (opts.length) {
      voiceSel.value = opts[0]; selectedVoice = opts[0];
    }
  } catch (e) {
    logEvent('voice load error', { error: e.message });
  }
}
if (voiceSel) {
  voiceSel.addEventListener('change', () => {
    selectedVoice = voiceSel.value || '';
    try { localStorage.setItem('chessVoice', selectedVoice); } catch (e) { /* ignore */ }
  });
  loadVoices();
}

// ---- dark / light theme (per browser; the no-flash setter runs in <head>) ----
(function () {
  const root = document.documentElement;
  const btn = $('themeBtn');
  function sync() {
    if (btn) btn.querySelector('.material-symbols-outlined').textContent =
      (root.getAttribute('data-theme') === 'dark' ? 'light_mode' : 'dark_mode');
  }
  if (btn) btn.addEventListener('click', () => {
    const n = (root.getAttribute('data-theme') === 'dark') ? 'light' : 'dark';
    root.setAttribute('data-theme', n);
    try { localStorage.setItem('chessTheme', n); } catch (e) { /* ignore */ }
    sync();
  });
  sync();
})();

// ---- name capture (the chip opens it; it never blocks the board) ----
nameChip.addEventListener('click', openNameDialog);
nameSave.addEventListener('click', saveNameFromDialog);
nameSkip.addEventListener('click', closeNameDialog);
nameInput.addEventListener('keydown', e => { if (e.key === 'Enter') saveNameFromDialog(); });
refreshNameChip();

// The starting position as a preview until Connect creates the game.
renderBoard(previewBoard());
