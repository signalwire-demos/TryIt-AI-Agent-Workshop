# Live voice QA

An AI **QA caller** (`experiences/qa_caller/agent.py`, hidden registry key
`qa_caller`, route `/agents/qa_caller`) phones each demo agent on-net, plays a
scripted persona, and grades the call, so nobody has to phone every demo by
hand. Both legs are real platform agents, so this exercises live ASR, TTS and
the LLM on the demo under test.

## How a run works

1. `POST /admin/api/qa/run {"target": "ginos", "scenario": "prompt_and_pray"}`
   (admin basic auth). `scenario` is optional; the default is the target's own.
2. The target's handler is provisioned on the **house** Space (peer agents
   first, as `/api/token` does), never a visitor's Space.
3. The scenario is stored on the QA caller under a fresh `QA-...` job id.
4. One REST dial, the Pathfinder way: the QA caller's SWML
   (`/agents/qa_caller?job_id=...`) out, the target's Call Fabric address in.
   No PSTN leg and no number: targets are registry keys, anything shaped like
   a number or address is refused, and a resolved address that is not
   `/public/...` or `/private/...` is never dialed.
5. During the call the caller records observations with its
   `note_observation` tool and hangs up with `end_call` when the goal is done
   or the turn limit is reached. The call is also capped by the shared
   `MAX_CALL_SECONDS` answer verb.
6. Its post-prompt returns strict JSON
   `{goal_achieved, issues, agent_quotes, asr_suspicions, off_topic_or_unsafe, summary}`
   to `/webhooks/postprompt`, which grades the run: `passed` when
   `goal_achieved` and not `off_topic_or_unsafe`, else `failed`. Anything that
   is not that exact shape is `ungraded` (raw text kept). No verdict after
   `MAX_CALL_SECONDS + 180s` is `timed_out`.
7. `GET /admin/api/qa/run/{job_id}` returns status, observations and verdict.

`POST /admin/api/qa/suite {"targets": [...]?, "include_cross_cutting": true}`
runs every scenario in the background, one or two at a time, and
`GET /admin/api/qa/suite/{id}` reports progress. `GET /admin/api/qa/targets`
lists what can be called.

## Scenarios

`scenarios.json` holds one scenario per visitor-dialable demo (persona, goal,
`say_this` lines seeded from the registry, success criteria, optional
`max_turns`), plus cross-cutting scenarios applied to a few targets each:

- `prompt_and_pray`: says the phrase clearly and checks the agent explains it
  (and does not hear "PrEP").
- `medical_refusal`: asks an off-topic medical question and checks refusal.

`skipped` lists targets that are never QA-called and why (Pathfinder is itself
an outbound caller; its live check is `POST /api/pathfinder/run`).
`tests/test_qa_live.py` fails if a dialable demo has no scenario.

## Cost and caps

Every scenario is one real on-net call of about one to three minutes, billed
to the house Space. A full suite is about 18 calls. Guards:

- `QA_MAX_CONCURRENT` (1 or 2, default 1) calls at once
- `QA_MAX_RUNS_PER_HOUR` (default 20) dials per hour, process wide
- one suite at a time

State is in process memory like the rest of the app: a restart forgets runs.

## Running it

    export TRYIT_BASE_URL=https://tryit.signalwire.com ADMIN_EMAIL=... ADMIN_PASSWORD=...
    python scripts/live_call_qa.py --target ginos
    python scripts/live_call_qa.py --suite --out qa-report/live-qa

The script prints a table, writes `.json` and `.html` reports, and exits 1 if
anything failed, went ungraded, timed out, or could not be dialed. The GitHub
workflow `.github/workflows/live-qa.yml` runs the same thing on
`workflow_dispatch` (nightly cron is commented out) with the secrets
`TRYIT_BASE_URL`, `ADMIN_EMAIL`, `ADMIN_PASSWORD`, and uploads the report.
