# TryIt AI Agent Workshop

The code behind https://tryit.signalwire.com.

**Repository:** `signalwire-demos/TryIt-AI-Agent-Workshop` (private).

tryit is SignalWire's public demo portal. A visitor opens a link, picks a demo, and talks to a live AI agent in a browser call. There is no sign-up and no login.

**Who uses it**

- Sales and Solutions Architects run demos from it on calls and at events.
- Event follow-up emails link to it, so prospects try the product after a talk.
- Workshop attendees use the AI Agent Workshop page at `/` to build an agent step by step.

The repo began as "AI Agent Showcase" and still uses that name in places (the page title of `/experiences`, the `/health` payload, test names).

## This repo is public

`signalwire-demos/TryIt-AI-Agent-Workshop` is public. Nothing in it may depend on staying hidden:

- No credentials in the repo, ever. Every secret comes from the environment (see [Hosting](#hosting-dokku)). `.env` is gitignored.
- The agent routes' basic-auth credentials are not secret from visitors. The workshop shows them on each step card, and every handler written into a visitor's connected space carries them. Treat them as a speed bump against scanners, not as access control.
- No internal tracker references (private issue numbers, ticket ids) in code, comments or commits.

## Which SignalWire space it runs on

tryit runs on one **house space**: `workshops.signalwire.com`.

- It moved there from `demo.signalwire.com` on 2026-10-13 (commit `5fc4856`, notes in `tests/test_workshop_lines.py`).
- The app reads the space from `SIGNALWIRE_SPACE_NAME`, `SIGNALWIRE_PROJECT_ID` and `SIGNALWIRE_TOKEN`. In production these come from the repo's `TRYIT_SIGNALWIRE_*` Actions secrets (see [Hosting](#hosting-dokku)).
- Space owner and admins: `[PLACEHOLDER: who owns the workshops space and who has admin access]`.
- The workshops space is **shared** with SignalWire workshops. Do not clean up or delete resources in it without checking who else uses them.

What lives in the house space:

- Every demo's AI agent as a SWML webhook resource named `showcase-<key>`. The app creates and updates these at boot and on each token request (`swx/provision.py`).
- Phone numbers for the workshop steps (`showcase-workshop-<slug>-line` resources, `workshop_lines.py`).
- All anonymous visitor calls, Pathfinder runs, and live QA calls. These are billed to this space.

A visitor can also **connect their own space** on the site. Their credentials stay in process memory only, and demos they provision go into their space, not the house space.

## Architecture

One Python process serves everything.

```
browser ──HTTPS──> FastAPI app (uvicorn, one Dokku process)
   │                 ├─ pages: Jinja templates + static web/ files
   │                 ├─ JSON APIs: tokens, chat, space connect, admin
   │                 └─ AI agents: one AgentBase per demo, served at /agents/<key>
   │                          ▲ SWML fetch, SWAIG tool calls, post-prompt
   └──WebRTC──> SignalWire (house space) ──────┘
```

**Startup.** The `Procfile` runs `python main.py`. `main.py` loads `.env` and calls `create_server()` in `app.py`. That builds the settings (`config.py`), the database (`db.py`), and the stored secrets (`app_secrets.py`). Then it creates the SDK's `AgentServer`, mounts static files, adds 17 routers from `routes/`, and registers every live agent from `experiences/registry.py`.

**Backend.**

- Python SDK: `signalwire-sdk` (pinned in `requirements.txt`), imported as `from signalwire import AgentBase, SwaigFunctionResult`.
- Each demo is an `AgentBase` subclass. It serves its own SWML with an `ai` verb. Its tools are SWAIG functions that this process answers.
- After each call, SignalWire posts the post-prompt result to `/webhooks/postprompt`. The app stores it in the `calls` table and the page shows "what the AI captured".
- REST API (through `swx/provision.py`): SWML webhook resources, phone routes, phone numbers, and guest tokens (`POST /api/fabric/guests/tokens`, 2-hour expiry).
- AI chat: `swx/ai_chat.py` speaks the `/api/ai/chat` protocol for the chat demos.
- Pathfinder and the live QA caller place on-net calls with `POST /api/calling/calls`.

**Frontend.**

- `templates/` holds Jinja pages: the workshop (`/`), the demo shell (`/experiences`), native demo pages, and admin.
- `web/` is served at `/static`. `web/apps/<key>/` holds standalone "hosted" demo apps, shown in an iframe at `/apps/<key>/`. `web/apps/_bridge.js` connects each hosted app to the shell.
- Browser SDK: every page and hosted app loads one build, `@signalwire/js` (currently 4.0.0-rc.5), pinned with an integrity hash. The version, hash and date of the last live verification live in `docs/browser_sdk.json`; `tests/test_sdk_pinned.py` fails if any page differs. `/apps/_bridge.js` loads after it in every hosted app. The healthcare address widget (`web/apps/healthcare/address-widget.umd.js`) bundles its own `@signalwire/js` 4.0.0-rc.3, which nothing here tracks.
- A browser call works like this: the page fetches `/api/token/<key>`, gets a guest token and a Call Fabric address, then dials it over WebRTC.

**State.**

- Database: `DATABASE_URL` (Postgres in production, SQLite by default). Tables: `calls`, `engagement_events`, `app_secrets`, `workshop_lines`, `connected_spaces`, `guide_questions`. Tables are created at boot. There are no migrations.
- Sessions, rate limits, connected-space credentials and SSE streams live in process memory. That is why the app must run as **exactly one process**.

**Other providers.** Models are named in SWML (for example `gpt-4o-mini`, `gpt-4.1-mini`); there is no direct OpenAI client. Voices come from ElevenLabs, Inworld and Rime by voice string. Demos also call TMDB (cinebot), RapidAPI Real-Time Amazon Data (santa), Google Maps APIs (cabby, housecall), Trestle IQ (housecall), Open-Meteo and icanhazdadjoke (workshop). The QA harness in `qa/converse` uses Anthropic.

**SignalWire docs**

- Agents SDK: https://signalwire.com/docs/server-sdks/guides/agent-base
- SWAIG: https://signalwire.com/docs/server-sdks/guides/swaig
- Agent security and signing: https://signalwire.com/docs/server-sdks/guides/security
- SWML `ai` verb: https://signalwire.com/docs/swml/reference/ai
- Browser SDK: https://signalwire.com/docs/browser-sdk
- Resources: https://signalwire.com/docs/platform/resources
- REST APIs: https://signalwire.com/docs/apis

## Repo layout

| Path | What it is |
|---|---|
| `main.py` | Entry point. Loads `.env`, starts uvicorn. |
| `app.py` | Builds the app: middleware, static mounts, routers, agent registration. |
| `config.py` | `Settings` from environment variables. Works out `APP_URL`. |
| `app_secrets.py` | Generates and stores SWML, post-prompt, admin and SWAIG secrets when unset. |
| `db.py`, `models.py` | SQLAlchemy engine and tables. |
| `sessions.py` | Anonymous `sw_session` cookie and per-session state. |
| `ratelimit.py` | In-process rate limiters. |
| `workshop_lines.py` | Phone lines for workshop steps. |
| `experiences/` | `registry.py` (every demo), `common.py` (shared agent mixin), one package per agent, `workshop_steps/`, `workshop_staging/`. |
| `routes/` | FastAPI routers: pages, tokens, chat, space connect, webhooks, admin, per-demo APIs. |
| `swx/` | SignalWire REST helpers: provisioning, credential checks, AI chat, phone formatting. |
| `templates/` | Jinja pages and partials. |
| `web/` | Static JS, CSS, media, and hosted apps under `web/apps/`. |
| `admin/` | Admin auth, queries, SWAIG liveness validator. |
| `workshop/` | Live Wire event bus and post-prompt normalization for the workshop page. |
| `knowledge/` | Docs corpus and BM25 search used by the workshop help agent. |
| `qa/` | `converse/` (AI conversation QA) and `live/` (live-call QA scenarios). |
| `scripts/` | Drift check, SDK canary, live QA, line provisioning, smoke tests, knowledge build. |
| `tests/` | pytest suite, `e2e/` Playwright suite, `route_manifest.json`. |
| `docs/` | `upstream_ports.json` (drift watch list) and `staging-workshop.md`. |
| `Procfile`, `app.json`, `.python-version` | Dokku process (one), health check and Python version. |
| `.env.example` | Every environment variable name. No values. |

## Experiences

The visitor URL is `https://tryit.signalwire.com/experiences#/<key>`, for example `#/healthcare` or `#/order_desk`. `web/shell.js` reads the hash. Native demos load `/experiences/<key>/partial`. Hosted demos load `/apps/<key>/` in an iframe.

Every experience is a dict in `experiences/registry.py`. The left menu comes from `/api/nav`, built from the same registry.

| Key | Title | Agent route | Agent code | UI | Upstream |
|---|---|---|---|---|---|
| sidecar | Sales Copilot | /agents/sidecar | experiences/sidecar | templates/sidecar.html | signalwire-demos/sidecar |
| order_desk | Order Desk | /agents/order_desk | experiences/order_desk | templates/order_desk.html | signalwire-demos/chat-order-status |
| healthcare | Healthcare Front Desk | /agents/healthcare | experiences/riverside | web/apps/healthcare | signalwire-demos/healthcare-front-desk |
| guacamole | Order at the drive-thru | /agents/guacamole | experiences/guacamole | web/apps/guacamole | signalwire-demos/holyguacamole |
| ginos | Gino's Pizza | /agents/ginos | experiences/ginos | web/apps/ginos | signalwire-demos/ginospizza |
| bobbys | Bobby's Table | /agents/bobbys | experiences/bobbys | web/apps/bobbys | signalwire-demos/bobbystable |
| insurance_claims | Auto claim intake | /agents/insurance_claims | experiences/insurance_claims | web/apps/insurance_claims | signalwire/ai_chat |
| blackjack | Blackjack | /agents/blackjack | experiences/blackjack | web/apps/blackjack | signalwire-demos/blackjack |
| santa | Santa's Hotline | /agents/santa | experiences/santa | web/apps/santa | signalwire-demos/santa |
| cinebot | Cinebot | /agents/cinebot | experiences/cinebot | web/apps/cinebot | signalwire-demos/cinebot |
| afterhours | AfterHours HVAC | /agents/afterhours | experiences/afterhours | web/apps/afterhours | signalwire-demos/afterhours |
| utility | Volt Electric | /agents/utility | experiences/utility | web/apps/utility | signalwire-demos/utility |
| pathfinder | Pathfinder | /agents/pathfinder | experiences/pathfinder | web/apps/pathfinder | signalwire-demos/pathfinder |
| cabby | Cabby | /agents/cabby | experiences/cabby | web/apps/cabby | signalwire-demos/cabby |
| housecall | HouseCall | /agents/housecall | experiences/housecall | templates/housecall.html | signalwire-demos/housecall |
| penny | Penny, the guarded host | /agents/penny | experiences/penny | templates/penny.html | signalwire/signalwire-python (tutorial) |
| assistant_live | Call the assistant | /agents/assistant_live | experiences/assistant_live | templates/assistant_live.html | signalwire-demos/personal-assistant |
| assistant | Personal Assistant | none (scripted replay) | none | templates/assistant.html | signalwire-demos/personal-assistant |
| veronica | Veronica | none (scripted replay) | none | templates/veronica.html | signalwire-demos/veronica |
| postpromptviewer | Post-Prompt Viewer | none | none | external frame | signalwire-demos/postpromptviewer |

Hidden entries (not in the menu): `concierge` (guide that transfers to other demos), `sidecar_customer` (the buyer side of Sales Copilot), `pathfinder_ivr` (the phone tree Pathfinder navigates), `qa_caller` (admin-only live QA caller), and `workshop` (kept so old links 404 cleanly).

Menu extras: "Workshop" links to `/`, and "Recipes" links out to https://signalwire.com/developers/demos/.

**The workshop.** `/` is the AI Agent Workshop. Its steps are agents in `experiences/workshop_steps` at `/agents/workshop/<slug>` (`hello`, `tool`, `skills`, `complete`, plus `complete-video` and `complete-outbound`). `/staging` is an unlisted A/B copy built from `experiences/workshop_staging`. Turn it off with `WORKSHOP_STAGING=0`.

**Workshop handlers on the house space.** Each step has one shared SWML handler, `showcase-workshop-<slug>`, whose URL carries no session. The browser dial sends the session as `userVariables.showcase_session_id`, and the step agent reads it from there. Older builds made one handler per visitor per step (`showcase-workshop-<slug>-<8 chars>`) and never deleted them. To clear those, and any same-name duplicates, run `python -m scripts.prune_workshop_handlers` in the Replit Shell. It only lists what it would delete; add `--delete` to remove them. It never touches a resource a phone number is routed to.

**Pathfinder** is the one demo that calls out. It places one on-net REST call between two agents in the same space (the visitor's connected space, or the house space). The phone tree lives only in `experiences/pathfinder/trees.py` and is never sent to the navigator. `POST /api/calling/calls` needs a `from` value even for this on-net leg.

**"View Python source" links.** This repo is private, so the workshop page links to a read-only copy of the step agents under `tryit/` in the public repo `signalwire-demos/workshop`. When you change a file in `experiences/workshop_steps/` or `experiences/workshop_staging/`, run `bash scripts/export_workshop_source.sh <path to a workshop checkout>`, then open a PR there. `tests/test_workshop_source_export.py` fails if the page links a step the script does not copy.

**Live voice QA.** An admin-only caller (`qa_caller`) phones each demo on-net on the house space and grades the call. See `qa/live/README.md`. Each run is a real billed call.

## Add a new experience

Follow an existing demo of the same kind. `santa` is a good hosted example. `order_desk` is a good native example.

1. **Write the agent.** Create `experiences/<key>/agent.py` with `class MyAgent(ShowcaseAgentMixin, AgentBase)`.
   - Call `super().__init__(name="<key>", route="/agents/<key>")`.
   - Set a post prompt (`self.set_post_prompt(...)`), or the post-call webhook never fires. `tests/test_agent.py` checks this.
   - Call `self.showcase_setup()` last in `__init__`. It caps calls at 300 seconds, adds brand and scope prompt sections, and reports tool activity to the page.
   - In `on_swml_request`, call `self.record_call_start(request_data)`.
   - Build media URLs with `self.media_url("<path under web/>")`.
2. **Register it.** Add a factory and an entry in `experiences/registry.py`. Required fields: `key`, `title`, `route`, `live`, `channel` (`video`, `voice` or `voice+chat`), `group`, `thumb`, `features` (2 to 4), `positioning`, `say_this`, `code_answers`, `source_repo`, `agent_factory`. Add `hosted_ui: True` for a hosted app. Copy text rules are tested: no em dash, and no "just", "simply" or "easy".
3. **Build the UI.** Pick one:
   - Hosted: `web/apps/<key>/index.html`. Include `../_bridge.js`. Fetch `/api/token/<key>` and dial the returned address.
   - Native: `templates/<key>.html`, `templates/partials/<key>_content.html`, and a JS module that registers in `window.SHOWCASE_DEMOS` with a `destroy()` that hangs up. Add it to `CASES` in `tests/test_demo_module_contract.py`.
4. **Wire the tests.**
   - Hosted apps: add a `CONNECT` entry in `tests/e2e/contract.spec.js`, then record visual baselines with `npm run test:update` in `tests/e2e`.
   - If `source_repo` is in `signalwire-demos`, add an entry to `docs/upstream_ports.json` with `reviewed_sha` set to the upstream commit you ported from.
   - Make sure it starts anonymously (`tests/test_every_demo_starts_anonymously.py`), or add it to `NOT_STARTABLE` with a reason.
   - Optional: regenerate `tests/route_manifest.json` (recipe in `tests/test_route_manifest.py`).
5. **Run `pytest`** and the e2e suite. Then make one live call on a dev deploy before publishing.

## Local development

Requirements: Python 3.11, Node 20 (for the e2e suite only).

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # fill in your own sandbox space, never the house space
python main.py              # http://localhost:5000
```

Real calls need a public URL, because SignalWire fetches SWML from the app. Tunnel the port and set `SWML_PROXY_URL_BASE` to the tunnel URL before starting. Provisioning is turned off on temporary hosts (trycloudflare, ngrok and similar).

Tests:

```bash
pytest                                  # unit and integration
cd tests/e2e && npm ci && npx playwright install chromium
E2E_PYTHON=../../.venv/bin/python npm test   # browser contract + visual tests
```

### Environment variables

`.env.example` lists every variable the code reads, with comments. Names only. The main ones:

| Variable | Purpose | Required |
|---|---|---|
| `SIGNALWIRE_SPACE_NAME` | House space host | Yes |
| `SIGNALWIRE_PROJECT_ID` | House space project ID | Yes |
| `SIGNALWIRE_TOKEN` | House space API token | Yes |
| `APP_URL` | Public base URL, with `https://` | Yes in production |
| `SWML_PROXY_URL_BASE` | Overrides `APP_URL` (for tunnels) | No |
| `DATABASE_URL` | Postgres URL. Defaults to local SQLite | Yes in production |
| `ADMIN_EMAIL` | Login for `/admin` | Yes to use `/admin` |
| `ADMIN_PASSWORD` | Password for `/admin`. Generated if unset | No |
| `SWML_BASIC_AUTH_USER`, `SWML_BASIC_AUTH_PASSWORD` | Basic auth on agent routes. Password generated if unset | No |
| `POSTPROMPT_AUTH_USER`, `POSTPROMPT_AUTH_PASSWORD` | Basic auth on `/webhooks/postprompt`. Password generated if unset | No |
| `SIGNALWIRE_SWAIG_SECRET` | SWAIG secret. Generated if unset | No |
| `SIGMOND_SEARCH_URL`, `_USER`, `_PASSWORD`, `_INDEX` | Knowledge search for workshop versions 3 and 4 and the help agent | No |
| `TMDB_API_KEY` | Cinebot movie data | Yes for cinebot |
| `GOOGLE_MAPS_API_KEY` | Cabby and HouseCall maps | Yes for cabby |
| `RAPIDAPI_KEY` | Santa product photos. Built-in catalog without it | No |
| `INSURANCE_SECRET`, `INSURANCE_KEY` | Insurance claims chat gateway | No |
| `TOKEN_*`, `EVENTS_*`, `CHAT_*` | Rate limits and retention | No |
| `API_BUDGET_<PROVIDER>_PER_HOUR` | Process-wide hourly cap on a paid API: `GOOGLE_MAPS` (300), `TMDB` (3000), `RAPIDAPI` (100), `TRESTLE` (60). Over the cap a demo behaves as if that API were down. Set on the host with `dokku config:set tryit ...`; the deploy leaves it alone | No |

Generated secrets are stored in the `app_secrets` table and reused on restart. The admin login is printed to the log at boot when the password was generated.

## Hosting: Dokku

tryit runs on the signalwire-demos Dokku host as the app `tryit`, deployed by `.github/workflows/deploy.yml` on every push to `main` (or by hand from the Actions tab).

| Item | Value |
|---|---|
| Dokku app | `tryit` |
| URLs | `https://tryit.signalwire.io`, and `https://tryit.signalwire.com` once its DNS points at the Dokku host |
| Database | Dokku Postgres service `tryit-db`, linked to the app (sets `DATABASE_URL`) |
| Process | `web=1`, from the `Procfile` |
| Python | `.python-version` |
| Health check | `/health`, from `app.json`. A release that never answers is not put live |

**Secrets.** The deploy passes the app an explicit list, never every org secret. Set these as repo Actions secrets:

| Secret | Becomes | Required |
|---|---|---|
| `TRYIT_SIGNALWIRE_SPACE_NAME`, `TRYIT_SIGNALWIRE_PROJECT_ID`, `TRYIT_SIGNALWIRE_TOKEN` | House space credentials | Yes, once `tryit.signalwire.com` points here |
| `TRYIT_SIGNALWIRE_PHONE_NUMBER` | `SIGNALWIRE_PHONE_NUMBER` | No |
| `TRYIT_ADMIN_EMAIL`, `TRYIT_ADMIN_PASSWORD` | `/admin` login | Email yes to use `/admin`; password generated if unset |
| `TRYIT_SWML_BASIC_AUTH_PASSWORD`, `TRYIT_POSTPROMPT_AUTH_PASSWORD`, `TRYIT_SIGNALWIRE_SWAIG_SECRET` | Webhook auth | No, generated and stored if unset |
| `GOOGLE_MAPS_API_KEY`, `TMDB_API_KEY`, `RAPIDAPI_KEY`, `TRESTLE_API_KEY` (set as `HOUSECALL_TRESTLE_API_KEY`; used only with `HOUSECALL_TRESTLE_ENRICHMENT_ENABLED`) | Demo API keys | See [Environment variables](#environment-variables) |
| `SIGMOND_SEARCH_URL`, `SIGMOND_SEARCH_USER`, `SIGMOND_SEARCH_PASSWORD` | Knowledge search | No |
| `INSURANCE_SECRET`, `INSURANCE_KEY` | Claims chat gateway | No |

The house-space names carry a `TRYIT_` prefix because the org's `SIGNALWIRE_*` secrets belong to a different space and must never fill in for them. `SIGNALWIRE_SIGNING_KEY` is deliberately not set: visitors connect their own spaces, and those webhooks are signed with the visitor's key, not the house key.

**House credentials follow the domain.** The app repoints the house space's demo handlers at its own `APP_URL` when visitors load pages. So the deploy hands over house credentials only when `tryit.signalwire.com` resolves to the Dokku host. Before that the app runs on `tryit.signalwire.io` with house demos off, so it cannot take the demos away from the copy serving the canonical domain.

To test house demos before the domain moves, set the repo variable `TRYIT_HOUSE_DEMOS=on` and redeploy. While it is on, this copy and the one on `tryit.signalwire.com` take the house handlers from each other whenever either serves a page, so calls go to whichever served last. Delete the variable and redeploy to turn it off; the next page load on the other copy takes the handlers back.

With no `TRYIT_SIGNALWIRE_*` secrets set, the repo variable `TRYIT_HOUSE_FROM_ORG=on` borrows the org's `SIGNALWIRE_*` credentials instead. That is the shared demo space, not the house space: the demos create their `showcase-*` handlers there and calls bill there, so the two copies do not contend, but the workshop step numbers (which live in the house space) do not appear. A stand-in for testing only.

Rules:

- Run exactly one process. Never scale `web` above 1 and never add workers. Sessions, rate limits, connected-space credentials and SSE streams are in memory.
- A deploy restarts the process, which ends every visitor session and SSE stream. Avoid deploying during a live workshop.

**How to check what is live.** Static files carry `?v=<timestamp>`, the newest file time under `web/` at boot. Compare files under `/static/` with the repo, or check `/health` (`{"status":"healthy","app":"signalwire-showcase"}`).

## Domain

| Item | Value |
|---|---|
| Domain | `tryit.signalwire.com` |
| DNS managed in | `[PLACEHOLDER]` |
| Who controls the DNS record | `[PLACEHOLDER]` |
| Record type and target | A record to the Dokku host |
| TLS | Let's Encrypt, issued by the deploy |

## CI

Workflows in `.github/workflows/`:

| Workflow | When | What it does | Secrets (names) |
|---|---|---|---|
| `deploy.yml` | push to `main`, manual | Deploys to Dokku (see [Hosting](#hosting-dokku)) | `DOKKU_HOST`, `DOKKU_SSH_PRIVATE_KEY` (org), the secrets above |
| `ci.yml` | push, PR | JS and shell syntax checks, pytest in 3 shards | none |
| `e2e.yml` | push, PR | Playwright contract and visual tests | none |
| `nightly.yml` | daily 07:23 UTC | Upstream drift check (below), and CDN script drift: every pinned browser library vs npm `latest` (`scripts/cdn_drift.py`, report only) | `SLACK_WEBHOOK_URL` (optional) |
| `sdk-canary.yml` | Mondays | Runs pytest on the newest `signalwire-sdk`. Opens an issue on failure | none |
| `qa-converse.yml` | Mondays | AI conversation QA | `ANTHROPIC_API_KEY` |
| `live-qa.yml` | manual | Live calls against the deployment | `TRYIT_BASE_URL`, `TRYIT_ADMIN_EMAIL`, `TRYIT_ADMIN_PASSWORD` (the same login the deploy gives the app) |

As of the handoff, no Actions secrets are set on the repo. `qa-converse.yml` and `live-qa.yml` need theirs added before they can work.

### Nightly check

**What it checks.** Most demos are copies ("ports") of a repo in the `signalwire-demos` org. The `upstream-drift` job runs `scripts/upstream_drift.py`. For each port in `docs/upstream_ports.json`, it fetches the upstream repo's default branch and lists every commit after the `reviewed_sha` we recorded. Penny is watched inside `signalwire/signalwire-python` (only `tutorial/full-guardrails-agent`).

**What counts as a failure.**

- Exit 1, drift: upstream has commits we have not reviewed.
- Exit 2, error: an upstream could not be checked (repo gone or renamed, network failure, or `reviewed_sha` rewritten by a force-push).

When `SLACK_WEBHOOK_URL` is unset, the job opens or updates one GitHub issue titled "Upstream drift: ...". The job fails on drift either way.

**What to do when it fails.**

1. Open the run log or the "Upstream drift" issue. It lists each commit and maps upstream files to local files.
2. Run it locally: `python scripts/upstream_drift.py` (or `--only <key>`).
3. For each commit, decide: port it, or decline it.
   - Port: copy the change into the local files, run tests, then make a live call if it changes call behavior.
   - Decline: add the commit to `accounted_for` in `docs/upstream_ports.json` with a one-line reason.
4. Set `reviewed_sha` to the upstream tip and add a dated line to `notes`.
5. Never bump `reviewed_sha` without reading the commits. That hides real fixes.
6. For exit 2, fix the `repo` URL or `reviewed_sha` in the manifest.

A standing decision recorded in the manifest: hosted apps load `@signalwire/client`. Upstream demos moved to `@signalwire/js` v4. Pin bumps of `@signalwire/js` upstream are declined until someone moves every hosted app at once, with a live call.

**Secrets it needs.** None to run. `SLACK_WEBHOOK_URL` is optional, for Slack posts instead of an issue.

## Ownership

| Role | Name |
|---|---|
| Maintainer | `[PLACEHOLDER: new maintainer]` |
| Backup | `[PLACEHOLDER]` |
| Original author | Jon Gray |

## Known issues and open items

- **Favicon.** Marketing asked for a favicon. A fix merged on 2026-10-26, and on 2026-11-25 the live site serves `/favicon.ico`, `/favicon.svg` and `/apple-touch-icon.png`. `[PLACEHOLDER: marketing to confirm the icon shows in their browsers, then close this item]`.
- **Nightly drift check.** It is green as of 2026-11-25: every upstream commit up to that date is ported or declined in `docs/upstream_ports.json`. Expect new drift whenever the upstream demos change.
- **Santa: one live call needed before the next publish.** The fix changes santa to receive-only video so no camera prompt appears. Confirm Santa's avatar still renders.
- **Santa: transcripts are stored.** `routes/webhooks.py` keeps the whole post-prompt payload, including `call_log` (the full transcript), in `calls.raw_payload` with no expiry. Santa talks to children. Decide whether to drop `call_log` for santa, or add a retention limit. The privacy page says transcripts are kept, so update it if this changes. Legal should review `web/apps/santa/privacy.html`.
- **`@signalwire/client` is loaded without a version.** A new CDN release changes production with no deploy. Consider pinning it.
- **Browser SDK upgrades.** The nightly CDN drift job (`scripts/cdn_drift.py`) opens a pull request when npm has a newer `@signalwire/js`, mermaid or chart.js: new version and hash on every page, and `live_verified` in `docs/browser_sdk.json` reset to null. Merge it after CI, e2e and test calls (one native demo, one hosted app, the workshop widget), and set `live_verified` to that date.
- **SDK version.** `requirements.txt` sets a floor (`signalwire-sdk>=3.18.2`), not a pin, so every deploy installs the newest release and the org's nightly SDK drift job redeploys the app when a new one ships. The weekly canary still runs the suite against the newest release.
- **Older copy in the org.** `signalwire-demos/AI-Agent-Showcase` holds an older version of this code (last push 2026-09-25). Deploy from TryIt-AI-Agent-Workshop only.
- **Stale items in code.** `pytest.ini` filters warnings from the old `signalwire_agents` package. `tests/route_manifest.json` leaves out `healthcare` and `insurance_claims`. Some registry `template` fields for hosted apps point to files that do not exist (unused, because hosted apps redirect first). `swx/provision.py` says numbers are "never purchased", but `purchase_number` exists and the workshop setup can buy numbers.
