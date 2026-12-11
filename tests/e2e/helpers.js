// Shared plumbing for the e2e specs: server constants, network sandboxing,
// the SDK stub and the faked /api/token response.
const fs = require('fs');
const path = require('path');

const REPO = path.resolve(__dirname, '..', '..');
const APPS_DIR = path.join(REPO, 'web', 'apps');
const PORT = Number(process.env.E2E_PORT || 5391);
const BASE_URL = `http://127.0.0.1:${PORT}`;
// Fixed SWML basic-auth creds the webServer is started with, so a test can
// POST to an agent route exactly as the SignalWire platform would.
const SWML_USER = 'e2e';
const SWML_PASSWORD = 'e2e-swml-pass';

const FAKE_SDK = fs.readFileSync(path.join(__dirname, 'fake-signalwire.js'), 'utf8');
// What the faked healthcare chat gateway hands back for `start`.
const FAKE_CHAT_HANDLE = 'e2e.fake.healthcare.chat-handle.0000';
const FAKE_GREETING = "Hi, I'm Ava from Riverside Family Health. What's your full name?";
// Same for the Harbor & Pine claims chat, which also opens on load.
const FAKE_GREETINGS = {
  healthcare: FAKE_GREETING,
  insurance: "Hi, I'm Riley with Harbor & Pine. I'm sorry about the accident. Is everyone safe?",
};

/** Every hosted demo: a directory under web/apps with an index.html. */
function hostedApps() {
  return fs.readdirSync(APPS_DIR, { withFileTypes: true })
    .filter((d) => d.isDirectory() && !d.name.startsWith('_'))
    .filter((d) => fs.existsSync(path.join(APPS_DIR, d.name, 'index.html')))
    .map((d) => d.name)
    .sort();
}

function fakeAddress(key) { return `/public/e2e-${key}-agent`; }

function isSdkUrl(u) {
  return (u.hostname === 'cdn.signalwire.com' && u.pathname.startsWith('/@signalwire/'))
    // blackjack vendors its own copy of the SDK next to its app.js
    || (u.origin === BASE_URL && /^\/apps\/[^/]+\/signalwire\.js$/.test(u.pathname));
}

/**
 * Sandbox a page: serve the SDK stub, fake /api/token/<key>, and abort every
 * request that is not to the local server. CI has no outbound network, and a
 * half-loaded Google Font or YouTube embed would make screenshots flaky.
 */
async function sandbox(page) {
  const blocked = [];
  await page.route('**/*', async (route) => {
    const u = new URL(route.request().url());
    if (isSdkUrl(u)) {
      return route.fulfill({ status: 200, contentType: 'application/javascript', body: FAKE_SDK });
    }
    if (u.origin === BASE_URL) {
      const m = u.pathname.match(/^\/api\/token\/([\w-]+)$/);
      if (m) {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ token: `e2e.fake.${m[1]}.token`, address: fakeAddress(m[1]) }),
        });
      }
      // The healthcare and claims pages open their chat on load. With no Space
      // the real gateway answers `start` with an error, so answer it the way a
      // configured one would (later turns still reach the server and fail).
      const chat = u.pathname.match(/^\/api\/(healthcare|insurance)\/chat\/?$/);
      if (chat && route.request().method() === 'POST') {
        let body = {};
        try { body = JSON.parse(route.request().postData() || '{}'); } catch (e) {}
        if (body.method === 'start') {
          return route.fulfill({
            status: 200,
            contentType: 'application/json',
            headers: { 'X-Chat-Handle': FAKE_CHAT_HANDLE },
            body: JSON.stringify({ greeting: FAKE_GREETINGS[chat[1]], status: 'started' }),
          });
        }
      }
      // The pages pin every CDN script with an integrity hash, and this
      // sandbox swaps the SDK for FAKE_SDK, whose hash cannot match. Strip the
      // hashes from what the test browser is served (HTML attributes and the
      // loaders' SDK_SRI literals); production files keep them.
      const type = route.request().resourceType();
      if (type === 'document' || type === 'script') {
        const resp = await route.fetch();
        const body = (await resp.text())
          .replace(/\s+integrity="sha384-[A-Za-z0-9+/=]+"/g, '')
          .replace(/"sha384-[A-Za-z0-9+/=]+"/g, '""');
        return route.fulfill({ response: resp, body });
      }
      return route.continue();
    }
    if (u.protocol === 'data:' || u.protocol === 'blob:') return route.continue();
    blocked.push(u.href);
    return route.abort('blockedbyclient');
  });
  return blocked;
}

module.exports = {
  REPO, APPS_DIR, PORT, BASE_URL, SWML_USER, SWML_PASSWORD,
  FAKE_GREETING, hostedApps, fakeAddress, sandbox,
};
