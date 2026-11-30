// Voice orb: a minimal click-to-call UI stage for audio-only demos, styled
// after the SDK Workshop dial-strip orb. The orb never mints tokens, never
// dials, and never touches fetch/ShowcaseCall directly — it is a pure UI
// controller. The owning demo module binds its click to its own
// ShowcaseCall connect()/disconnect(), and drives orb.setState() from
// ShowcaseCall's onStateChange hook plus orb.attachMedia() once a call is
// live, so the ring and soundwave lanes react to the real remote/local audio.
class CallOrb {
  constructor(stageEl) {
    this.stage = stageEl;
    this.state = 'idle';
    this.handlers = { onCall: () => {}, onHangup: () => {} };
    this.audioCtx = null;
    this.analyser = null;
    this.micAnalyser = null;
    this.raf = null;
    this.vol = 0;
    this.reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    this.btn = document.createElement('button');
    this.btn.type = 'button';
    this.btn.className = 'voice-orb';
    this.btn.setAttribute('aria-label', 'Click to call');

    const glyph = document.createElement('span');
    glyph.className = 'orb-glyph';
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('fill', 'currentColor');
    path.setAttribute('d', 'M6.62 10.79a15.05 15.05 0 006.59 6.59l2.2-2.2a1 1 0 011.01-.24 11.36 11.36 0 003.57.57 1 1 0 011 1V20a1 1 0 01-1 1A17 17 0 013 4a1 1 0 011-1h3.5a1 1 0 011 1 11.36 11.36 0 00.57 3.57 1 1 0 01-.25 1.02z');
    svg.appendChild(path);
    glyph.appendChild(svg);
    this.btn.appendChild(glyph);

    const canvas = document.createElement('canvas');
    canvas.className = 'orb-canvas';
    canvas.width = 120;
    canvas.height = 120;
    this.btn.appendChild(canvas);
    this.canvas = canvas;

    this.label = document.createElement('span');
    this.label.className = 'orb-label';
    this.label.textContent = 'Click to call';

    this.waves = document.createElement('div');
    this.waves.className = 'orb-waves';
    this.waves.hidden = true;
    const agentLane = this._lane('Agent');
    const youLane = this._lane('You');
    this.waves.appendChild(agentLane.wrap);
    this.waves.appendChild(youLane.wrap);
    this.remoteWave = agentLane.canvas;
    this.micWave = youLane.canvas;

    this.stage.appendChild(this.btn);
    this.stage.appendChild(this.label);
    this.stage.appendChild(this.waves);

    this._onClick = () => {
      if (this.audioCtx && this.audioCtx.state === 'suspended') {
        this.audioCtx.resume().catch(() => {});
      }
      if (this.state === 'idle') this.handlers.onCall();
      else this.handlers.onHangup();
    };
    this.btn.addEventListener('click', this._onClick);
  }

  _lane(labelText) {
    const wrap = document.createElement('span');
    wrap.className = 'orb-lane';
    const lbl = document.createElement('span');
    lbl.className = 'orb-lane-label';
    lbl.textContent = labelText;
    const canvas = document.createElement('canvas');
    canvas.className = 'orb-wave';
    canvas.width = 64;
    canvas.height = 28;
    wrap.appendChild(lbl);
    wrap.appendChild(canvas);
    return { wrap, canvas };
  }

  bind({ onCall, onHangup } = {}) {
    this.handlers.onCall = onCall || (() => {});
    this.handlers.onHangup = onHangup || (() => {});
  }

  setState(state) {
    this.state = state;
    this.btn.classList.toggle('is-connecting', state === 'connecting');
    this.btn.classList.toggle('is-live', state === 'live');
    this.waves.hidden = state !== 'live';
    let label = 'Click to call';
    if (state === 'connecting') label = 'Cancel call';
    else if (state === 'live') label = 'Hang up';
    this.label.textContent = state === 'idle' ? 'Click to call' : label;
    this.btn.setAttribute('aria-label', label);
    if (state === 'live' && !this.reduced) this._startLoop();
    else this._stopLoop();
  }

  attachMedia(remoteStream, localStream) {
    if (this.reduced) return;
    if (!remoteStream && !localStream) return;
    if (!this.audioCtx) {
      this.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (this.audioCtx.state === 'suspended') {
      this.audioCtx.resume().catch(() => {});
    }
    const ctx = this.audioCtx;
    if (remoteStream && !this.analyser) {
      const a = ctx.createAnalyser();
      a.fftSize = 256;
      ctx.createMediaStreamSource(remoteStream).connect(a);
      this.analyser = a;
    }
    if (localStream && !this.micAnalyser) {
      const a = ctx.createAnalyser();
      a.fftSize = 256;
      ctx.createMediaStreamSource(localStream).connect(a);
      this.micAnalyser = a;
    }
    if (this.state === 'live') this._startLoop();
  }

  // Additive hook: re-tap the "You" wave lane's analyser onto a fresh local
  // stream (e.g. after a mic switch swapped the outgoing track). No-op if
  // there's no AudioContext yet or no stream to tap. ShowcaseCall calls this
  // when an orb is bound via bindOrb(); it's a safe no-op otherwise.
  updateLocalStream(stream) {
    if (this.reduced || !this.audioCtx || !stream) return;
    if (this.audioCtx.state === 'suspended') {
      this.audioCtx.resume().catch(() => {});
    }
    this.micAnalyser = null;
    const a = this.audioCtx.createAnalyser();
    a.fftSize = 256;
    this.audioCtx.createMediaStreamSource(stream).connect(a);
    this.micAnalyser = a;
  }

  _startLoop() {
    if (this.raf) return;
    const loop = () => {
      this._drawRing();
      this._drawWave(this.remoteWave, this.analyser, '#6ea0ff');
      this._drawWave(this.micWave, this.micAnalyser, '#F72A72');
      this.raf = requestAnimationFrame(loop);
    };
    this.raf = requestAnimationFrame(loop);
  }

  _stopLoop() {
    if (this.raf) {
      cancelAnimationFrame(this.raf);
      this.raf = null;
    }
  }

  _drawRing() {
    const canvas = this.canvas;
    const g = canvas.getContext('2d');
    const W = canvas.width;
    g.clearRect(0, 0, W, W);
    if (!this.analyser) return;
    const data = new Uint8Array(this.analyser.frequencyBinCount);
    this.analyser.getByteFrequencyData(data);
    let sum = 0;
    for (let i = 2; i < 40; i++) sum += data[i];
    const vol = Math.min(1, (sum / 38) / 140);
    this.vol = this.vol * 0.7 + vol * 0.3;
    const C = W / 2;
    const base = W * 0.3;
    const t = performance.now() / 1000;
    g.beginPath();
    const PTS = 72;
    for (let i = 0; i <= PTS; i++) {
      const th = (i / PTS) * Math.PI * 2;
      const wob = Math.sin(th * 3 + t * 2.1) * 0.35 + Math.sin(th * 5 - t * 1.7) * 0.3 + Math.sin(th * 8 + t * 3.3) * 0.2;
      const r = base * (1 + 0.03 * Math.sin(t * 1.4) + this.vol * 0.38 * wob);
      const x = C + Math.cos(th) * r;
      const y = C + Math.sin(th) * r;
      if (i === 0) g.moveTo(x, y);
      else g.lineTo(x, y);
    }
    g.closePath();
    g.lineWidth = 2.4;
    g.strokeStyle = '#6ea0ff';
    g.shadowColor = '#044EF4';
    g.shadowBlur = 14 + this.vol * 26;
    g.stroke();
  }

  _drawWave(canvas, analyser, color) {
    if (!canvas) return;
    const g = canvas.getContext('2d');
    const W = canvas.width;
    const H = canvas.height;
    g.clearRect(0, 0, W, H);
    const BARS = 5;
    const bw = 8;
    const gap = (W - BARS * bw) / (BARS + 1);
    let bands = [0, 0, 0, 0, 0];
    if (analyser) {
      const data = new Uint8Array(analyser.frequencyBinCount);
      analyser.getByteFrequencyData(data);
      for (let b = 0; b < BARS; b++) {
        let s = 0;
        const from = 1 + b * 3;
        for (let i = from; i < from + 3; i++) s += data[i];
        bands[b] = Math.min(1, (s / 3) / 160);
      }
      bands = [bands[3], bands[1], bands[0], bands[2], bands[4]];
    }
    for (let b = 0; b < BARS; b++) {
      const h = Math.max(4, bands[b] * (H - 8));
      const x = gap + b * (bw + gap);
      const y = (H - h) / 2;
      g.fillStyle = color;
      g.globalAlpha = 0.35 + bands[b] * 0.65;
      g.beginPath();
      g.roundRect(x, y, bw, h, 4);
      g.fill();
    }
    g.globalAlpha = 1;
  }

  detach() {
    this._stopLoop();
    this.btn.removeEventListener('click', this._onClick);
    if (this.audioCtx) {
      try { this.audioCtx.close(); } catch (e) { /* already closed */ }
      this.audioCtx = null;
    }
    this.analyser = null;
    this.micAnalyser = null;
    [this.btn, this.label, this.waves].forEach((el) => {
      if (el && el.parentNode) el.parentNode.removeChild(el);
    });
  }
}

window.CallOrb = CallOrb;
