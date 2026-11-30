# Browser e2e tests

Playwright tests that load the real pages in Chromium against a locally
started app. Nothing reaches the network: the SignalWire SDK is replaced by
`fake-signalwire.js`, `/api/token/<key>` is faked, and every non-local
request is aborted.

| Spec | What it checks |
|---|---|
| `contract.spec.js` | For every hosted app in `web/apps/` (found at runtime), clicking its connect control calls `client.dial()` once, with `to` = the token's address, `audio.autoGainControl: false` and a `userVariables` object, and no page errors. Guacamole: a picked voice arrives as `userVariables.voice`, and the real agent route renders that voice from it. Blackjack: clicking the placeholder starts a call. Cinebot: a `video_available` event opens the trailer and POSTs `/api/cinebot/trailer/hold` with its `call_id`. |
| `visual.spec.js` | Screenshots of each hosted app's idle state, plus `/` (workshop landing) and `/experiences` (portal), at 1280x900 (`desktop`) and 390x844 (`phone`). Animations are off, the clock is fixed, `Math.random` is seeded, and video/iframe/canvas boxes are masked. |

A new app directory needs an entry in `CONNECT` in `contract.spec.js`, or the
suite fails. Use `null` for an app with no browser call.

## Running

```bash
cd tests/e2e
npm ci
npx playwright install chromium    # CI adds --with-deps
E2E_PYTHON=/path/to/venv/bin/python npm test
```

`playwright.config.js` starts `uvicorn main:app` on port 5391 (override with
`E2E_PORT`). It uses `E2E_PYTHON`, else `<repo>/.venv/bin/python`, else
`python`. The server starts without house SignalWire creds, with throwaway
SQLite databases in the OS temp dir, and with fixed SWML basic auth
(`e2e` / `e2e-swml-pass`, in `helpers.js`) so tests can POST to agent routes.

From Python, `pytest tests/test_e2e_browser.py` runs the same suite. It
skips when node, `node_modules/@playwright/test` or Chromium is missing, so
a plain `pytest` never fails for lack of node. Set `E2E_SKIP=1` to skip it
on purpose.

Other scripts: `npm run test:contract`, `npm run test:visual`.

## Refreshing screenshot baselines

After an intended UI change:

```bash
npm run test:update     # playwright test visual.spec.js --update-snapshots
```

Then review and commit the PNGs under `__screenshots__/<project>/`. Fonts
and anti-aliasing vary by OS, so the baselines are rendered on Linux, the
same as CI. If CI and your machine disagree, run the `e2e (browser)`
workflow by hand with **update_snapshots** checked and commit the
`e2e-baselines` artifact it uploads.

When a run fails, the HTML report is in `playwright-report/` and the
expected/actual/diff images are in `test-results/`. CI uploads both as the
`e2e-report` artifact.
