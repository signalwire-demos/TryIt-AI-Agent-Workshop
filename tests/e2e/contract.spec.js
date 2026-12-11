// UI -> agent contract: what each hosted demo actually hands client.dial().
//
// Why this exists: a UI control can save a choice that nothing ever sends to
// the agent (a voice dropdown that writes localStorage only, say). Source
// greps and agent unit tests stay green when the break is in the seam
// between them. These tests run the real page against a stub SDK
// (fake-signalwire.js), capture the dial options, and -- for guacamole --
// feed them to the real agent route to close the loop.
const fs = require('fs');
const path = require('path');
const { test, expect } = require('@playwright/test');
const {
  APPS_DIR, SWML_USER, SWML_PASSWORD, FAKE_GREETING, hostedApps, fakeAddress, sandbox,
} = require('./helpers');

// An app whose call starts inside a vendored widget rather than at a click.
const WIDGET = Symbol('widget');
// An app whose Call button only dials after a live chat session (escalate + call-token
// through the chat gateway), which the sandbox does not fake.
const CHAT_FIRST = Symbol('chat-first');

// How to start a call in each hosted app. A new app dir with no entry fails
// the suite on purpose: decide its connect control (or say why it has none).
const CONNECT = {
  afterhours: '#connect-btn',
  blackjack: '#connectBtn',
  bobbys: '#connect-btn',
  cabby: '#call-btn',
  cinebot: '#connectBtn',
  chess: '#connectBtn',
  coffee_shop: '#connectBtn',
  ginos: '#connectBtn',
  guacamole: '#connectBtn',
  // Start opens the age / parental-consent gate; the call dials only after
  // an answer (upstream 0ddc09f). A list is clicked in order.
  santa: ['#startBtn', '#ageGate13'],
  utility: '#call-btn',
  // Server-side tree runner: no browser call, no SDK on the page.
  pathfinder: null,
  // Chat first; the call starts inside the vendored address widget, which
  // bundles its own SDK the stub cannot capture. Its own test is below.
  healthcare: WIDGET,
  // Harbor & Pine claims: chat first; #talk escalates the live chat into a call.
  insurance_claims: CHAT_FIRST,
};

async function openApp(page, app) {
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e && e.stack || e)));
  await sandbox(page);
  await page.goto(`/apps/${app}/`, { waitUntil: 'load' });
  return errors;
}

async function dialsOf(page) {
  return page.evaluate(() => window.__dials || []);
}

test.describe('every hosted app has a contract entry', () => {
  test('no hosted app is missing from the connect map', () => {
    const missing = hostedApps().filter((a) => !(a in CONNECT));
    expect(missing, 'add these to CONNECT in contract.spec.js').toEqual([]);
    expect(hostedApps().length).toBeGreaterThanOrEqual(10);
  });
});

for (const app of hostedApps()) {
  const selector = CONNECT[app];

  test(`${app}: connect dials the agent with the contract options`, async ({ page }) => {
    test.skip(selector === undefined, 'no CONNECT entry (reported by the map test)');
    test.skip(selector === WIDGET, 'call starts inside a vendored widget; covered by its own test');
    test.skip(selector === CHAT_FIRST, 'call needs a live chat session the sandbox does not fake');
    const errors = await openApp(page, app);

    if (selector === null) {
      const src = fs.readFileSync(path.join(APPS_DIR, app, 'app.js'), 'utf8');
      expect(src, `${app} has no connect control but dials`).not.toContain('.dial(');
      await page.waitForTimeout(500);
      expect(await dialsOf(page)).toEqual([]);
      expect(errors).toEqual([]);
      return;
    }

    for (const step of [].concat(selector)) await page.locator(step).click();
    await expect.poll(() => dialsOf(page).then((d) => d.length), { message: 'dial() was never called' })
      .toBeGreaterThan(0);
    // Let the fake call join and the app settle, so errors in the joined
    // handlers surface too; then make sure nothing dialled twice.
    await page.waitForTimeout(600);

    const dials = await dialsOf(page);
    expect(dials, 'dial() called more than once for one click').toHaveLength(1);
    const d = dials[0];
    expect(d.__argCount, 'dial(address, options): the v4 SDK takes the address first').toBe(2);
    expect(d.to).toBe(fakeAddress(app));
    expect(typeof d.audio, `audio must be a constraints object, got ${JSON.stringify(d.audio)}`).toBe('object');
    expect(d.audio.autoGainControl).toBe(false);
    expect(d.userVariables && typeof d.userVariables).toBe('object');
    expect(Array.isArray(d.userVariables)).toBe(false);
    expect(errors).toEqual([]);
  });
}

test('healthcare: chat opens with Ava, and Call mints the guest token first', async ({ page }) => {
  const tokenFetches = [];
  page.on('request', (r) => { if (new URL(r.url()).pathname === '/api/token/healthcare') tokenFetches.push(r.url()); });
  const errors = await openApp(page, 'healthcare');
  const widget = page.locator('#launcher > *');
  // The chat opened on load and shows the gateway's greeting, not an error card.
  await expect(widget.locator('.overlay-body')).toContainText(FAKE_GREETING);
  await expect(widget.locator('.error-card')).toHaveCount(0);
  expect(errors).toEqual([]);
  // Past this point the widget dials for real, which the sandbox blocks, so
  // only the token handoff is checked.
  // Call mints the real guest token before the widget dials (the widget is
  // mounted with placeholders so its Call control shows at all).
  const minted = await widget.evaluate(async (w) => {
    w.switchToVoice().catch(() => {});
    for (let i = 0; i < 40 && w.token === 'pending'; i++) await new Promise((r) => setTimeout(r, 50));
    return { token: w.token, destination: w.destination };
  });
  expect(tokenFetches).toHaveLength(1);
  expect(minted).toEqual({ token: 'e2e.fake.healthcare.token', destination: fakeAddress('healthcare') });
});

// The voice pickers keep the choice in the visitor's own browser and send it
// on the dial as userVariables.voice; the agent validates it per call. There
// is no server-side store, so one visitor's pick can never change another's.
// Each test picks a non-default voice, checks it rides the dial, then hands
// the captured userVariables to the real agent (the way the platform does, as
// vars.userVariables on the SWML fetch) and checks the voice it will speak.
async function voiceRoundTrip(page, request, { app, connect, agentPath }) {
  const errors = await openApp(page, app);
  const select = page.locator('#voiceSelect');
  await expect.poll(() => select.locator('option').count()).toBeGreaterThan(1);

  const defaultVoice = await select.inputValue();
  expect(defaultVoice).toBe('elevenlabs.adam');
  const values = await select.locator('option').evaluateAll((os) => os.map((o) => o.value));
  const picked = values.find((v) => v && v.startsWith('elevenlabs.') && !v.includes('adam'))
    || values.find((v) => v && v !== defaultVoice && !v.includes('adam'));
  expect(picked, 'need a non-default voice in the dropdown').toBeTruthy();
  // force: blackjack keeps the native <select> visually hidden behind its
  // custom dropdown; the select is still the source of truth.
  await select.selectOption(picked, { force: true });

  await connect(page);
  await expect.poll(() => dialsOf(page).then((d) => d.length)).toBe(1);
  const [dial] = await dialsOf(page);
  expect(dial.userVariables.voice).toBe(picked);

  const agentSwml = async (userVariables) => {
    const resp = await request.post(agentPath, {
      headers: { Authorization: 'Basic ' + Buffer.from(`${SWML_USER}:${SWML_PASSWORD}`).toString('base64') },
      data: { call: { call_id: `e2e-${app}-voice` }, vars: { userVariables } },
    });
    expect(resp.status(), await resp.text()).toBe(200);
    const doc = await resp.json();
    const ai = doc.sections.main.find((s) => s.ai);
    expect(ai, 'SWML has no ai verb').toBeTruthy();
    return JSON.stringify(ai.ai.languages);
  };

  const spoken = await agentSwml(dial.userVariables);
  // Voice ids look like "elevenlabs.alice" or "inworld.Alex:inworld-tts-1.5-max";
  // the agent's language entry carries the engine and the voice name.
  const [engine, rest] = picked.split('.');
  const name = rest.split(':')[0];
  expect(spoken).toContain(name);
  expect(spoken).toContain(engine);
  expect(spoken).not.toContain('adam');

  // A call without a pick (or with a forged one) gets the default.
  expect(await agentSwml({ ...dial.userVariables, voice: undefined })).toContain('adam');
  expect(await agentSwml({ ...dial.userVariables, voice: 'evil.voice' })).toContain('adam');
  expect(errors).toEqual([]);
}

test('guacamole: the picked voice rides the dial and the agent speaks it', async ({ page, request }) => {
  await voiceRoundTrip(page, request, {
    app: 'guacamole', agentPath: '/agents/guacamole',
    connect: (p) => p.locator('#connectBtn').click(),
  });
});

test('afterhours: the picked voice rides the dial and the agent speaks it', async ({ page, request }) => {
  await voiceRoundTrip(page, request, {
    app: 'afterhours', agentPath: '/agents/afterhours',
    connect: (p) => p.locator('#connect-btn').click(),
  });
});

test('blackjack: the picked dealer voice rides the dial and the agent speaks it', async ({ page, request }) => {
  await voiceRoundTrip(page, request, {
    app: 'blackjack', agentPath: '/agents/blackjack',
    connect: (p) => p.locator('#video-placeholder').click(),
  });
});

test('chess: the picked Sigmond voice rides the dial and the agent speaks it', async ({ page, request }) => {
  await voiceRoundTrip(page, request, {
    app: 'chess', agentPath: '/agents/chess',
    connect: (p) => p.locator('#connectBtn').click(),
  });
});

test('chess: the dial names this visitor\'s own game', async ({ page }) => {
  const errors = await openApp(page, 'chess');
  await page.locator('#connectBtn').click();
  await expect.poll(() => dialsOf(page).then((d) => d.length)).toBe(1);
  const [d] = await dialsOf(page);
  expect(d.userVariables.game_id).toMatch(/^[0-9a-f]{32}$/);
  expect(d.video).toBe(false);
  expect(d.receiveVideo).toBe(true);
  expect(errors).toEqual([]);
});

test('blackjack: clicking the dealer placeholder starts a call', async ({ page }) => {
  const errors = await openApp(page, 'blackjack');
  await page.locator('#video-placeholder').click();
  await expect.poll(() => dialsOf(page).then((d) => d.length)).toBe(1);
  const [d] = await dialsOf(page);
  expect(d.to).toBe(fakeAddress('blackjack'));
  // A second click while connecting must not dial again.
  await page.locator('#video-container').click({ force: true }).catch(() => {});
  await page.waitForTimeout(400);
  expect(await dialsOf(page)).toHaveLength(1);
  expect(errors).toEqual([]);
});

test('cinebot: video_available opens the trailer and holds the agent for that call', async ({ page }) => {
  const errors = await openApp(page, 'cinebot');
  const holds = [];
  await page.route('**/api/cinebot/trailer/hold', async (route) => {
    holds.push(route.request().postDataJSON());
    await route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' });
  });
  await page.route('**/api/cinebot/trailer/unhold', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' }));

  await page.locator('#connectBtn').click();
  await expect.poll(() => dialsOf(page).then((d) => d.length)).toBe(1);
  await page.waitForTimeout(300);

  const modal = page.locator('#trailerModal');
  await expect(modal).toHaveClass(/hidden/);
  await page.evaluate(() => window.__fakeSW.emitUserEvent({
    type: 'video_available',
    data: {
      call_id: 'platform-call-123',
      video: { key: 'dQw4w9WgXcQ', name: 'Official Trailer', site: 'YouTube', type: 'Trailer' },
    },
  }));

  await expect(modal).not.toHaveClass(/hidden/);
  await expect(page.locator('#trailerFrame')).toHaveAttribute('src', /youtube\.com\/embed\/dQw4w9WgXcQ/);
  await expect.poll(() => holds.length).toBeGreaterThan(0);
  expect(holds[0].call_id).toBe('platform-call-123');
  expect(holds[0].seconds).toBeGreaterThan(0);
  expect(errors).toEqual([]);
});

// HouseCall is an in-shell page (templates/housecall.html), not a hosted app,
// so the CONNECT map above does not cover it. Same contract, plus the two
// things the port depends on: the session id rides the dial (it is how the
// agent recognises a returning browser caller) and Trenton's tool calls land
// in the page's activity log.
test('housecall: the call page dials Trenton with the session and logs his tools', async ({ page }) => {
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e && e.stack || e)));
  await sandbox(page);
  await page.goto('/experiences/housecall', { waitUntil: 'load' });

  await page.locator('#connect-btn').click();
  await expect.poll(() => dialsOf(page).then((d) => d.length), { message: 'dial() was never called' }).toBe(1);
  await page.waitForTimeout(400);
  const [d] = await dialsOf(page);
  expect(d.to).toBe(fakeAddress('housecall'));
  expect(d.audio.autoGainControl).toBe(false);
  expect(d.userVariables.showcase_session_id, 'no session id: returning callers would never be recognised')
    .toBeTruthy();

  await page.evaluate(() => window.__fakeSW.emitUserEvent({
    type: 'tool_activity', name: 'search_properties',
    result: 'Found 5 properties. Property 1: A 3 bedroom home in Zilker.',
  }));
  await expect(page.locator('#housecall-log')).toContainText('search properties: Found 5 properties');
  expect(errors).toEqual([]);
});

// Penny (signalwire-python tutorial/full-guardrails-agent) is an in-shell page
// like HouseCall. Her log shows the reservation book's answer for each tool;
// the SDK's internal hangup_hook never appears there.
test('penny: the call page dials Penny and logs what the book said', async ({ page }) => {
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e && e.stack || e)));
  await sandbox(page);
  await page.goto('/experiences/penny', { waitUntil: 'load' });
  await expect(page.locator('#penny-try')).toContainText('K7QP4M');

  await page.locator('#connect-btn').click();
  await expect.poll(() => dialsOf(page).then((d) => d.length), { message: 'dial() was never called' }).toBe(1);
  await page.waitForTimeout(400);
  const [d] = await dialsOf(page);
  expect(d.to).toBe(fakeAddress('penny'));
  expect(d.audio.autoGainControl).toBe(false);

  await page.evaluate(() => {
    window.__fakeSW.emitUserEvent({ type: 'tool_activity', name: 'hangup_hook', result: '' });
    window.__fakeSW.emitUserEvent({
      type: 'tool_activity', name: 'find_tables',
      result: 'Open for 4 on Saturday, October 10: option 1, 7 PM.',
    });
  });
  await expect(page.locator('#penny-log')).toContainText('find tables: Open for 4');
  await expect(page.locator('#penny-log')).not.toContainText('hangup hook');
  expect(errors).toEqual([]);
});

// /staging is the hybrid workshop: the same page as /, fed the
// hybrid versions from experiences/workshop_staging. It must render those
// versions, show their real source, and leave / alone.
test('staging workshop: hybrid versions, real source, and a way back to /', async ({ page }) => {
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e && e.stack || e)));
  await sandbox(page);
  const resp = await page.goto('/staging', { waitUntil: 'load' });
  expect(resp.status()).toBe(200);
  expect(resp.headers()['x-robots-tag']).toBe('noindex, nofollow');
  const routes = await page.evaluate(() => STEPS_META.map((s) => s.route));
  expect(routes).toEqual(['/staging-hello', '/staging-tools', '/staging-knowledge', '/staging-complete']);
  await expect(page.locator('.staging-banner a[href="/"]')).toBeVisible();
  await page.locator('#start-workshop-btn').click();
  await expect(page.locator('body')).toContainText('v1_hello.py');
  await expect(page.locator('body')).toContainText('class HybridHelloAgent');
  expect(errors).toEqual([]);
});

test('current workshop still serves the Sigmond versions', async ({ page }) => {
  await sandbox(page);
  await page.goto('/', { waitUntil: 'load' });
  const routes = await page.evaluate(() => STEPS_META.map((s) => s.route));
  expect(routes).toEqual(['/hello', '/tool', '/skills', '/complete']);
  await expect(page.locator('.staging-banner')).toHaveCount(0);
});
