// @ts-check
const fs = require('fs');
const os = require('os');
const path = require('path');
const { defineConfig } = require('@playwright/test');
const { REPO, PORT, BASE_URL, SWML_USER, SWML_PASSWORD } = require('./helpers');

// Throwaway databases for the server under test. Wiped once, by the runner
// process only (workers load this file too, after the server is up).
const DATA_DIR = path.join(os.tmpdir(), `tryit-e2e-${PORT}`);
if (!process.env.TEST_WORKER_INDEX) {
  fs.rmSync(DATA_DIR, { recursive: true, force: true });
  fs.mkdirSync(DATA_DIR, { recursive: true });
}

// The python that has requirements.txt installed. The pytest wrapper passes
// its own interpreter; otherwise prefer a repo venv, then PATH.
function python() {
  if (process.env.E2E_PYTHON) return process.env.E2E_PYTHON;
  const venv = path.join(REPO, '.venv', 'bin', 'python');
  return fs.existsSync(venv) ? venv : 'python';
}

// House SignalWire creds are stripped: nothing here may reach a real Space.
const serverCmd = [
  'env -u SIGNALWIRE_PROJECT_ID -u SIGNALWIRE_TOKEN -u SIGNALWIRE_SPACE_NAME',
  // Empty, not unset: main.py's load_dotenv() fills absent variables only.
  'SIGMOND_SEARCH_URL= SIGMOND_SEARCH_USER= SIGMOND_SEARCH_PASSWORD=',
  `"${python()}" -m uvicorn main:app --host 127.0.0.1 --port ${PORT}`,
].join(' ');

const desktop = { viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 };
const phone = { viewport: { width: 390, height: 844 }, deviceScaleFactor: 1, isMobile: true, hasTouch: true };

module.exports = defineConfig({
  testDir: __dirname,
  outputDir: path.join(__dirname, 'test-results'),
  snapshotPathTemplate: '{testDir}/__screenshots__/{projectName}/{arg}{ext}',
  timeout: 45_000,
  expect: {
    timeout: 10_000,
    toHaveScreenshot: { maxDiffPixelRatio: 0.01, animations: 'disabled', caret: 'hide', scale: 'css' },
  },
  fullyParallel: true,
  workers: process.env.CI ? 2 : 4,
  retries: process.env.CI ? 1 : 0,
  reporter: [['list'], ['html', { outputFolder: path.join(__dirname, 'playwright-report'), open: 'never' }]],
  use: {
    baseURL: BASE_URL,
    browserName: 'chromium',
    permissions: ['microphone', 'camera'],
    serviceWorkers: 'block',
    launchOptions: {
      args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required'],
    },
    trace: 'retain-on-failure',
  },
  projects: [
    { name: 'contract', testMatch: /(contract|help)\.spec\.js/, use: desktop },
    { name: 'desktop', testMatch: /visual\.spec\.js/, use: desktop },
    { name: 'phone', testMatch: /visual\.spec\.js/, use: phone },
  ],
  webServer: {
    command: serverCmd,
    cwd: REPO,
    url: `${BASE_URL}/`,
    timeout: 120_000,
    reuseExistingServer: false,
    stdout: 'ignore',
    stderr: 'pipe',
    env: {
      DATABASE_URL: `sqlite:///${path.join(DATA_DIR, 'showcase.db')}`,
      UTILITY_DB_PATH: path.join(DATA_DIR, 'utility.db'),
      UTILITY_STATE_DB_PATH: path.join(DATA_DIR, 'utility_state.db'),
      CABBY_DB_PATH: path.join(DATA_DIR, 'cabby.db'),
      HOUSECALL_DB_PATH: path.join(DATA_DIR, 'housecall.db'),
      PENNY_DB_PATH: path.join(DATA_DIR, 'penny.db'),
      APP_URL: BASE_URL,
      SWML_BASIC_AUTH_USER: SWML_USER,
      SWML_BASIC_AUTH_PASSWORD: SWML_PASSWORD,
    },
  },
});
