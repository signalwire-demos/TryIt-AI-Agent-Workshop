// Visual regression: the idle state of every hosted demo, plus the workshop
// landing (/, which is the site root) and the showcase portal (/experiences), at desktop (1280x900) and phone (390x844).
// Viewport-only shots (not full page) keep baselines small and stable.
//
// Refresh baselines after an intended UI change:  npm run test:update
const { test, expect } = require('@playwright/test');
const { hostedApps, sandbox } = require('./helpers');

const PAGES = [
  { name: 'workshop-home', url: '/' },
  { name: 'portal-experiences', url: '/experiences' },
  ...hostedApps().map((app) => ({ name: `app-${app}`, url: `/apps/${app}/` })),
];

// Determinism: a fixed clock and a seeded Math.random, so greetings, "today"
// labels and shuffled tips render the same on every run.
const FIXED_TIME = new Date('2026-01-15T17:00:00Z');
const SEED_RANDOM = () => {
  let s = 0x2f6b1d;
  Math.random = () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 4294967296;
  };
};

// Media never renders the same frame twice (and the headless build ships no
// H.264), so video/iframe/canvas boxes are masked; their layout still counts.
// The REST status strip prints live request latencies ("200 36ms").
const MASK = 'video, iframe, canvas, .sw-statusbar-text, #api-ticker-text';

for (const p of PAGES) {
  test(`${p.name} idle`, async ({ page }) => {
    await page.clock.setFixedTime(FIXED_TIME);
    await page.addInitScript(SEED_RANDOM);
    await sandbox(page);
    const resp = await page.goto(p.url, { waitUntil: 'load' });
    expect(resp && resp.status(), `${p.url} did not load`).toBe(200);
    // Some pages hold a long-lived event stream open, so networkidle may
    // never arrive; it is a settle hint, not a requirement.
    await page.waitForLoadState('networkidle', { timeout: 3000 }).catch(() => {});
    await page.evaluate(() => document.fonts && document.fonts.ready);
    await page.evaluate(() => document.querySelectorAll('video').forEach((v) => {
      try { v.pause(); v.removeAttribute('autoplay'); } catch (e) {}
    }));
    await expect(page).toHaveScreenshot(`${p.name}.png`, {
      fullPage: false,
      mask: [page.locator(MASK)],
    });
  });
}
