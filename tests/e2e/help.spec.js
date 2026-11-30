// The Workshop help card on /staging. All /api/help/* and /api/relay/config calls are stubbed
// in the page; the SDK is the suite's fake. Nothing here reaches SignalWire or Sigmond's search.
const { test, expect } = require('@playwright/test');
const path = require('path');
const { sandbox, REPO } = require('./helpers');

// Review screenshots go to the gitignored test-results folder, never the tree.
const SHOTS = path.join(__dirname, 'test-results', 'screenshots');

// The suite's fake SDK is the older factory shape; the page and the help widget use the v4
// class shape (new SignalWire(provider, opts), call.status$). A tiny v4 stand-in, spec-local.
const V4_SDK = `(function () {
  var dials = (window.__dials = []);
  function Provider(c) { this.c = c; }
  function Client() {}
  Client.prototype.dial = function (dest, opts) {
    dials.push({ dest: dest, userVariables: (opts && opts.userVariables) || {} });
    var subs = [], status = 'connecting';
    function emit(st) { status = st; subs.slice().forEach(function (f) { f(st); }); }
    var call = {
      remoteStream: new AudioContext().createMediaStreamDestination().stream,
      status$: { subscribe: function (f) { subs.push(f); setTimeout(function () { if (status === 'connecting') emit('connected'); }, 40); } },
      hangup: function () { emit('disconnected'); return Promise.resolve(); },
      setInputVolume: function () { return Promise.resolve(); }
    };
    return new Promise(function (r) { setTimeout(function () { r(call); }, window.__dialDelay || 0); });
  };
  Client.prototype.disconnect = function () {};
  window.SignalWire = { SignalWire: Client, StaticCredentialProvider: Provider, __fake: true };
})();`;

async function stubHelp(page, opts = {}) {
  await page.route((u) => u.hostname === 'cdn.signalwire.com', (route) =>
    route.fulfill({ status: 200, contentType: 'application/javascript', body: V4_SDK }));
  if (opts.dialDelay) await page.addInitScript((d) => { window.__dialDelay = d; }, opts.dialDelay);
  const calls = { chat: [], configs: [] };
  await page.route('**/api/help/**', async (route) => {
    const u = new URL(route.request().url());
    if (u.pathname === '/api/help/history') return route.fulfill({ json: [] });
    if (u.pathname === '/api/help/chat') {
      calls.chat.push(JSON.parse(route.request().postData() || '{}'));
      return route.fulfill({ json: { reply: 'Tools are plain Python functions.', suggestions: ['Show me an example', 'What about knowledge?'] } });
    }
    return route.fulfill({ json: {} });
  });
  await page.route('**/api/workshop/numbers', (route) =>
    route.fulfill({ json: { numbers: { 'staging-hello': '+15555550100', 'staging-tools': '+15555550101', 'staging-knowledge': '+15555550102', 'staging-complete': '+15555550103' }, anonymous_calling: true } }));
  await page.route('**/api/relay/config*', async (route) => {
    const u = new URL(route.request().url());
    calls.configs.push(u.searchParams.get('route'));
    if (opts.slowConfig) await new Promise((r) => setTimeout(r, opts.slowConfig));
    return route.fulfill({ json: { token: 'e2e.fake.token', destination: '/public/e2e-help-agent' } });
  });
  return calls;
}

async function openStaging(page, extra = {}) {
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e && e.stack || e)));
  page.on('console', (m) => { if (m.type() === 'error' && !/ERR_BLOCKED_BY_CLIENT|ERR_NETWORK_IO_SUSPENDED/.test(m.text())) errors.push(m.text()); });
  await sandbox(page);
  const calls = await stubHelp(page, extra);
  await page.goto('/staging', { waitUntil: 'load' });
  await page.locator('#start-workshop-btn').click();
  await expect(page.locator('.hp-launch')).toBeVisible();
  return { errors, calls };
}

const starters = (page, route) => page.evaluate((r) => STEPS_META.find((s) => s.route === r).prompts.slice(0, 3), route);

// No house Space on the test server, so the page draws no orb. The numbers endpoint says
// anonymous calling is on (stubbed before the page boots) and the orb appears.
async function showOrbs(page) {
  await page.evaluate(() => { window._anonCalling = true; renderAll(); });
  await expect(page.locator('.step-section.active .voice-orb')).toHaveCount(1);
}

async function goToStep(page, route) {
  await page.evaluate((r) => setActiveStep(r), route);
}

test('help pill opens the card with this version\'s starters, then follows the page', async ({ page }) => {
  const { errors } = await openStaging(page);
  await expect(page.locator('.hp-card')).toBeHidden();
  await page.locator('.hp-launch').click();
  await expect(page.locator('.hp-card')).toBeVisible();
  await expect(page.locator('.hp-welcome .hp-chip')).toHaveCount(3);
  await goToStep(page, '/staging-tools');
  const tools = await starters(page, '/staging-tools');
  await expect(page.locator('.hp-welcome .hp-chip')).toHaveText(tools);
  // the page's own controls (the timeline) refresh the starters too
  await page.locator('.timeline-node').first().click();
  await expect(page.locator('.hp-welcome .hp-chip')).toHaveText(await starters(page, '/staging-hello'));
  expect(await page.locator('.hp-card').innerText()).not.toMatch(/sigmond/i);
  expect(errors).toEqual([]);
});

test('chat round trip sends the step slug and renders suggestions under the reply', async ({ page }) => {
  const { calls, errors } = await openStaging(page);
  await goToStep(page, '/staging-tools');
  await page.locator('.hp-launch').click();
  await page.locator('.hp-input').fill('What is a tool?');
  await page.locator('.hp-send').click();
  await expect(page.locator('.hp-bot').last()).toContainText('Tools are plain Python functions.');
  await expect(page.locator('.hp-next .hp-chip')).toHaveCount(2);
  expect(calls.chat[0]).toEqual({ message: 'What is a tool?', step: 'staging-tools' });
  expect(errors).toEqual([]);
});

test('voice starts an inline call, End clears it', async ({ page }) => {
  const { calls, errors } = await openStaging(page);
  await goToStep(page, '/staging-tools');
  await page.locator('.hp-launch').click();
  await page.locator('.hp-ft', { hasText: 'Voice' }).click();
  await expect(page.locator('.hp-call-area .hcw-callbar')).toBeVisible();
  await expect(page.locator('.hp-ft.hp-live')).toContainText('End');
  expect(calls.configs).toEqual(['help']);
  const dial = await page.evaluate(() => window.__dials[0].userVariables);
  expect(dial.step).toBe('staging-tools');
  expect(dial.channel).toBe('audio');
  await page.screenshot({ path: path.join(SHOTS, 'help-1280-voice-live.png') });
  await page.locator('.hp-ft.hp-live').click();
  await expect(page.locator('.hp-call-area .hcw-callbar')).toHaveCount(0);
  await expect(page.locator('.hp-ft', { hasText: 'Voice' })).toBeEnabled();
  expect(errors).toEqual([]);
});

test('switching versions mid-call keeps End reachable; the page orb is off during a help call', async ({ page }) => {
  const { errors } = await openStaging(page);
  await page.locator('.hp-launch').click();
  await page.locator('.hp-ft', { hasText: 'Voice' }).click();
  await expect(page.locator('.hp-ft.hp-live')).toContainText('End');
  await showOrbs(page);
  await goToStep(page, '/staging-knowledge');
  await expect(page.locator('.hp-ft.hp-live')).toBeVisible();
  await expect(page.locator('.voice-orb').first()).toBeDisabled();
  await page.locator('.hp-ft.hp-live').click();
  await expect(page.locator('.hp-call-area .hcw-callbar')).toHaveCount(0);
  await expect(page.locator('.voice-orb').first()).toBeEnabled();
  expect(errors).toEqual([]);
});

test('a page orb call started mid-chat disables Help Voice and Video', async ({ page }) => {
  const { errors } = await openStaging(page);
  await page.locator('.hp-launch').click();
  await page.locator('.hp-input').fill('hello');
  await page.locator('.hp-send').click();
  await expect(page.locator('.hp-bot').last()).toBeVisible();
  await showOrbs(page);
  const orb = page.locator('.step-section.active .voice-orb').first();
  await orb.scrollIntoViewIfNeeded();
  await orb.click();
  await expect(page.locator('.voice-orb.is-live')).toHaveCount(1);
  await expect(page.locator('.hp-ft', { hasText: 'Voice' })).toBeDisabled();
  await expect(page.locator('.hp-ft', { hasText: 'Video' })).toBeDisabled();
  // chat still works
  await expect(page.locator('.hp-input')).toBeEnabled();
  await orb.click();
  await expect(page.locator('.voice-orb.is-live')).toHaveCount(0);
  await expect(page.locator('.hp-ft', { hasText: 'Voice' })).toBeEnabled();
  expect(errors).toEqual([]);
});

test('a freshly rendered orb cannot start a second call during a help call', async ({ page }) => {
  const { errors } = await openStaging(page);
  await page.locator('.hp-launch').click();
  await page.locator('.hp-ft', { hasText: 'Voice' }).click();
  await expect(page.locator('.hp-ft.hp-live')).toContainText('End');
  await showOrbs(page);
  // the page re-renders its orbs; click one before the next sync can disable it
  await page.evaluate(() => {
    renderAll();
    const b = document.querySelector('.step-section.active .voice-orb');
    b.disabled = false;
    b.click();
  });
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => _voiceOrb.state)).toBe('idle');
  expect(await page.evaluate(() => window.__dials.length)).toBe(1);
  await page.locator('.hp-ft.hp-live').click();
  expect(errors).toEqual([]);
});

test('a failed help call never strands chat behind the rate limit', async ({ page }) => {
  await sandbox(page);
  await stubHelp(page);
  await page.route('**/api/help/chat', (route) =>
    route.fulfill({ status: 429, headers: { 'Retry-After': '2' }, json: { retry_after: 2 } }));
  await page.route('**/api/relay/config*', (route) =>
    route.fulfill({ status: 503, json: { error: 'This version is offline right now.' } }));
  await page.goto('/staging', { waitUntil: 'load' });
  await page.locator('#start-workshop-btn').click();
  await page.locator('.hp-launch').click();
  await page.locator('.hp-input').fill('hi');
  await page.locator('.hp-send').click();
  await expect(page.locator('.hp-status')).toBeVisible();
  await page.locator('.hp-ft', { hasText: 'Voice' }).click();
  await expect(page.locator('.hp-ft', { hasText: 'Voice' })).toBeEnabled();
  await page.waitForTimeout(3500);
  await page.locator('.hp-input').fill('hello again');
  await expect(page.locator('.hp-send')).toBeEnabled();
});

test('video opens the modal inside the viewport and End closes it', async ({ page }) => {
  const { calls, errors } = await openStaging(page);
  await page.locator('.hp-launch').click();
  await page.locator('.hp-ft', { hasText: 'Video' }).click();
  const modal = page.locator('.hcw-modal');
  await expect(modal).toBeVisible();
  expect(calls.configs).toEqual(['help-video']);
  const box = await modal.locator('> *').first().boundingBox();
  const vp = page.viewportSize();
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.y).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(vp.width + 1);
  expect(box.y + box.height).toBeLessThanOrEqual(vp.height + 1);
  await page.screenshot({ path: path.join(SHOTS, 'help-1280-video-modal.png') });
  await modal.getByRole('button', { name: 'End call' }).click();
  await expect(modal).toHaveCount(0, { timeout: 5000 });
  await expect(page.locator('.hp-ft', { hasText: 'Video' })).toBeEnabled();
  expect(errors).toEqual([]);
});

test('Cancel during connecting ends the call', async ({ page }) => {
  const { errors } = await openStaging(page, { slowConfig: 4000 });
  await page.locator('.hp-launch').click();
  await page.locator('.hp-ft', { hasText: 'Voice' }).click();
  const cancel = page.locator('.hp-ft', { hasText: 'Cancel' });
  await expect(cancel).toBeVisible();
  await cancel.click();
  await expect(page.locator('.hp-ft', { hasText: 'Voice' })).toBeEnabled();
  await page.waitForTimeout(4500);
  expect(await page.evaluate(() => window.__dials ? window.__dials.length : 0)).toBe(0);
  await expect(page.locator('.hp-call-area .hcw-callbar')).toHaveCount(0);
  expect(errors).toEqual([]);
});

const peekOf = (page, route) => page.evaluate((r) => STEPS_META.find((s) => s.route === r).helpPeek, route);

test('the peek bubble asks this version\'s question once, and asking it opens the chat', async ({ page }) => {
  const { calls, errors } = await openStaging(page);
  const q = await peekOf(page, '/staging-hello');
  const peek = page.locator('.hp-peek');
  await expect(peek).toBeVisible({ timeout: 7000 });
  await expect(peek.locator('.hp-peek-q')).toHaveText(q);
  expect(await peek.innerText()).not.toMatch(/sigmond/i);
  await peek.locator('.hp-peek-ask').click();
  await expect(page.locator('.hp-card')).toBeVisible();
  await expect(peek).toBeHidden();
  await expect(page.locator('.hp-bot').last()).toContainText('Tools are plain Python functions.');
  expect(calls.chat[0]).toEqual({ message: q, step: 'staging-hello' });
  expect(errors).toEqual([]);
});

test('dismissed peeks stay gone for that version; a new version gets its own', async ({ page }) => {
  const { errors } = await openStaging(page);
  const peek = page.locator('.hp-peek');
  await expect(peek).toBeVisible({ timeout: 7000 });
  await peek.locator('.hp-peek-x').click();
  await expect(peek).toBeHidden();
  await goToStep(page, '/staging-tools');
  await expect(peek.locator('.hp-peek-q')).toHaveText(await peekOf(page, '/staging-tools'), { timeout: 7000 });
  await peek.locator('.hp-peek-x').click();
  await goToStep(page, '/staging-hello');
  await page.waitForTimeout(5000);
  await expect(peek).toBeHidden();
  expect(errors).toEqual([]);
});

test('no peek during a help call, and the nudge stops once Help is opened', async ({ page }) => {
  const { errors } = await openStaging(page);
  const launch = page.locator('.hp-launch');
  expect(await launch.evaluate((b) => getComputedStyle(b).animationName)).toBe('hp-nudge');
  await launch.click();
  await page.locator('.hp-ft', { hasText: 'Voice' }).click();
  await expect(page.locator('.hp-ft.hp-live')).toContainText('End');
  await page.locator('.hp-close').click();
  await page.waitForTimeout(5000);
  await expect(page.locator('.hp-peek')).toBeHidden();
  expect(await launch.evaluate((b) => getComputedStyle(b).animationName)).toBe('none');
  await launch.click();
  await page.locator('.hp-ft.hp-live').click();
  expect(errors).toEqual([]);
});

test('reduced motion: no nudge, the peek still appears without animating', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openStaging(page);
  expect(await page.locator('.hp-launch').evaluate((b) => getComputedStyle(b).animationName)).toBe('none');
  const peek = page.locator('.hp-peek');
  await expect(peek).toBeVisible({ timeout: 7000 });
  expect(await peek.evaluate((b) => getComputedStyle(b).animationName)).toBe('none');
});

for (const [name, vp] of [['desktop', { width: 1280, height: 800 }], ['phone', { width: 390, height: 844 }]]) {
  test(`the peek sits above the launcher on screen (${name})`, async ({ page }) => {
    await page.setViewportSize(vp);
    await openStaging(page);
    const peek = page.locator('.hp-peek');
    await expect(peek).toBeVisible({ timeout: 7000 });
    const p = await peek.boundingBox();
    const l = await page.locator('.hp-launch').boundingBox();
    expect(p.x).toBeGreaterThanOrEqual(0);
    expect(p.x + p.width).toBeLessThanOrEqual(vp.width + 1);
    expect(p.y).toBeGreaterThanOrEqual(0);
    expect(p.y + p.height).toBeLessThanOrEqual(l.y);
    await page.screenshot({ path: path.join(SHOTS, `help-peek-${vp.width}.png`) });
  });
}

test('the launcher steps aside while the connect drawer is open', async ({ page }) => {
  await openStaging(page);
  await page.evaluate(() => {
    const d = document.getElementById('connect-drawer');
    d.hidden = false;
  });
  await expect(page.locator('.hp-launch')).toBeHidden();
  await page.evaluate(() => { document.getElementById('connect-drawer').hidden = true; });
  await expect(page.locator('.hp-launch')).toBeVisible();
});

test('desktop layout: pill clears the content and the event log; card resizes and stays on screen', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const { errors } = await openStaging(page);
  await page.screenshot({ path: path.join(SHOTS, 'help-1280-closed.png') });
  const pill = await page.locator('.hp-launch').boundingBox();
  const vp = page.viewportSize();
  expect(pill.y).toBeGreaterThan(vp.height * 0.3);
  expect(pill.y + pill.height).toBeLessThan(vp.height * 0.7);
  expect(pill.x + pill.width).toBeLessThanOrEqual(vp.width);
  await page.locator('.hp-launch').click();
  const card = page.locator('.hp-card');
  const before = await card.boundingBox();
  const grip = await page.locator('.hp-grip').boundingBox();
  await page.mouse.move(grip.x + 6, grip.y + 6);
  await page.mouse.down();
  await page.mouse.move(grip.x - 120, grip.y - 90, { steps: 6 });
  await page.mouse.up();
  const after = await card.boundingBox();
  expect(after.width).toBeGreaterThan(before.width + 40);
  expect(after.height).toBeGreaterThan(before.height + 30);
  for (const b of [before, after]) {
    expect(b.x).toBeGreaterThanOrEqual(0);
    expect(b.y).toBeGreaterThanOrEqual(0);
    expect(b.x + b.width).toBeLessThanOrEqual(vp.width + 1);
    expect(b.y + b.height).toBeLessThanOrEqual(vp.height + 1);
  }
  // drag far past the limits: still inside the viewport
  await page.mouse.move(after.x + 6, after.y + 6);
  await page.mouse.down();
  await page.mouse.move(0, 0, { steps: 6 });
  await page.mouse.up();
  const huge = await card.boundingBox();
  expect(huge.y).toBeGreaterThanOrEqual(0);
  expect(huge.x).toBeGreaterThanOrEqual(0);
  expect(huge.y + huge.height).toBeLessThanOrEqual(vp.height + 1);
  await page.screenshot({ path: path.join(SHOTS, 'help-1280-open.png') });
  expect(errors).toEqual([]);
});

for (const [name, vp] of [['desktop', { width: 1280, height: 900 }], ['phone', { width: 390, height: 844 }]]) {
  test(`no horizontal scroll with the card open (${name})`, async ({ page }) => {
    await page.setViewportSize(vp);
    const { errors } = await openStaging(page);
    await page.locator('.hp-launch').click();
    await expect(page.locator('.hp-card')).toBeVisible();
    const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(over).toBeLessThanOrEqual(0);
    const b = await page.locator('.hp-card').boundingBox();
    expect(b.x).toBeGreaterThanOrEqual(0);
    expect(b.x + b.width).toBeLessThanOrEqual(vp.width + 1);
    if (name === 'phone') await page.screenshot({ path: path.join(SHOTS, 'help-390-open.png') });
    expect(errors).toEqual([]);
  });
}

test('the current workshop at / has no help card and loads no help assets', async ({ page }) => {
  const seen = [];
  page.on('request', (r) => { if (/\/static\/help-/.test(r.url())) seen.push(r.url()); });
  await sandbox(page);
  await page.goto('/', { waitUntil: 'load' });
  await expect(page.locator('.hp-launch')).toHaveCount(0);
  expect(seen).toEqual([]);
  expect(await page.evaluate(() => typeof window.HelpPanel)).toBe('undefined');
});
