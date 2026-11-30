#!/usr/bin/env python3
"""Run live voice QA against a deployment's /admin/api/qa endpoints.

A QA caller agent phones each demo agent on-net (house Space, no PSTN),
follows a scripted persona from qa/live/scenarios.json, and grades the call
from its post-prompt. This script starts a single target or the full suite,
polls until every run finishes, prints a table, writes a JSON and an HTML
report, and exits 1 if any run failed, went ungraded, timed out, or could not
be dialed.

COST: every scenario is one real on-net call of roughly one to three minutes,
billed to the deployment's HOUSE space (platform ASR, TTS and LLM on both
legs). A full suite is about 18 calls. The server caps concurrency
(QA_MAX_CONCURRENT, 1 or 2) and dials per hour (QA_MAX_RUNS_PER_HOUR).

Environment:
    TRYIT_BASE_URL   e.g. https://tryit.signalwire.com
    ADMIN_EMAIL      admin basic-auth user
    ADMIN_PASSWORD   admin basic-auth password

Examples:
    python scripts/live_call_qa.py --target ginos
    python scripts/live_call_qa.py --target ginos --scenario prompt_and_pray
    python scripts/live_call_qa.py --suite --out qa-report
"""
import argparse
import html
import json
import os
import sys
import time
from pathlib import Path

import requests

BAD = ("failed", "ungraded", "dial_failed", "timed_out")
TERMINAL = ("passed", "failed", "ungraded", "dial_failed", "skipped", "timed_out")


class Api:
    def __init__(self, base: str, user: str, password: str):
        self.base = base.rstrip("/") + "/admin/api/qa"
        self.s = requests.Session()
        self.s.auth = (user, password)

    def _check(self, r):
        if r.status_code >= 400:
            raise SystemExit(f"{r.request.method} {r.url} -> {r.status_code}: {r.text[:300]}")
        return r.json()

    def post(self, path, body):
        r = self.s.post(self.base + path, json=body, timeout=60)
        if r.status_code == 502:      # a dial failure is a result, not a crash
            return r.json()
        return self._check(r)

    def get(self, path):
        return self._check(self.s.get(self.base + path, timeout=30))


def _row(item: dict) -> dict:
    res = item.get("result") or {}
    return {
        "target": item.get("target", ""), "scenario": item.get("scenario", ""),
        "status": item.get("status", ""), "job_id": item.get("job_id") or "",
        "reason": item.get("reason") or "",
        "summary": res.get("summary", ""), "issues": res.get("issues", []),
        "asr_suspicions": res.get("asr_suspicions", []),
        "agent_quotes": res.get("agent_quotes", []),
        "off_topic_or_unsafe": res.get("off_topic_or_unsafe"),
        "events": item.get("events", []), "raw_verdict": item.get("raw_verdict"),
        "elapsed": item.get("elapsed"),
    }


def run_one(api: Api, target: str, scenario: str | None, poll: float, timeout: float):
    body = {"target": target}
    if scenario:
        body["scenario"] = scenario
    state = api.post("/run", body)
    print(f"started {target} ({state.get('scenario')}) job={state.get('job_id')} "
          f"status={state.get('status')}")
    deadline = time.time() + timeout
    while state.get("status") not in TERMINAL and time.time() < deadline:
        time.sleep(poll)
        state = api.get(f"/run/{state['job_id']}")
    return [_row(state)]


def run_suite(api: Api, targets, cross: bool, poll: float, timeout: float):
    body = {"include_cross_cutting": cross}
    if targets:
        body["targets"] = targets
    started = api.post("/suite", body)
    sid = started["suite_id"]
    print(f"suite {sid}: {started['planned']} scenarios, concurrency "
          f"{started['concurrency']}, hourly cap {started['max_per_hour']}")
    deadline = time.time() + timeout
    view = api.get(f"/suite/{sid}")
    last = None
    while view["status"] == "running" and time.time() < deadline:
        counts = json.dumps(view.get("counts", {}), sort_keys=True)
        if counts != last:
            print(f"  {counts}")
            last = counts
        time.sleep(poll)
        view = api.get(f"/suite/{sid}")
    return [_row(i) for i in view["items"]]


def print_table(rows):
    w_t = max([6] + [len(r["target"]) for r in rows])
    w_s = max([8] + [len(r["scenario"]) for r in rows])
    print(f"\n{'TARGET'.ljust(w_t)}  {'SCENARIO'.ljust(w_s)}  {'STATUS'.ljust(11)}  NOTE")
    for r in rows:
        note = r["reason"] or r["summary"] or ""
        if r["issues"]:
            note = f"{len(r['issues'])} issue(s): {r['issues'][0]}"
        print(f"{r['target'].ljust(w_t)}  {r['scenario'].ljust(w_s)}  "
              f"{r['status'].ljust(11)}  {note[:90]}")


def write_reports(rows, out: Path, base: str):
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = {"base_url": base, "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "runs": rows}
    out.with_suffix(".json").write_text(json.dumps(doc, indent=2))
    esc = html.escape
    trs = []
    for r in rows:
        detail = "".join(
            f"<li><b>{esc(k)}</b>: {esc('; '.join(map(str, r[k])))}</li>"
            for k in ("issues", "asr_suspicions", "agent_quotes") if r[k])
        if r["raw_verdict"]:
            detail += f"<li><b>raw verdict</b>: <code>{esc(r['raw_verdict'][:800])}</code></li>"
        trs.append(
            f"<tr class='{esc(r['status'])}'><td>{esc(r['target'])}</td>"
            f"<td>{esc(r['scenario'])}</td><td>{esc(r['status'])}</td>"
            f"<td>{esc(r['summary'] or r['reason'])}<ul>{detail}</ul></td></tr>")
    out.with_suffix(".html").write_text(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Live voice QA</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font:14px/1.5 system-ui,sans-serif;margin:16px;background:#fff;color:#111}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:6px;vertical-align:top;text-align:left}}
tr.passed td:nth-child(3){{color:#060}}tr.failed td:nth-child(3),tr.ungraded td:nth-child(3),
tr.dial_failed td:nth-child(3),tr.timed_out td:nth-child(3){{color:#b00;font-weight:600}}
tr.skipped td{{color:#777}}ul{{margin:4px 0 0 16px;padding:0}}
@media (prefers-color-scheme: dark){{body{{background:#111;color:#eee}}td,th{{border-color:#444}}}}
</style></head><body>
<h1>Live voice QA</h1><p>{esc(base)} at {esc(doc['generated_at'])}</p>
<table><tr><th>Target</th><th>Scenario</th><th>Status</th><th>Summary</th></tr>
{''.join(trs)}</table></body></html>
""")
    print(f"\nwrote {out.with_suffix('.json')} and {out.with_suffix('.html')}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--target", help="one registry key, e.g. ginos")
    g.add_argument("--suite", action="store_true", help="run every scenario")
    ap.add_argument("--scenario", help="scenario id (default: the target's own)")
    ap.add_argument("--targets", help="suite only: comma separated subset")
    ap.add_argument("--no-cross-cutting", action="store_true",
                    help="suite only: skip prompt_and_pray / medical_refusal")
    ap.add_argument("--out", default="qa-report", help="report path without extension")
    ap.add_argument("--poll", type=float, default=10.0)
    ap.add_argument("--timeout", type=float, default=3 * 3600)
    args = ap.parse_args(argv)

    base = os.environ.get("TRYIT_BASE_URL", "").strip()
    user = os.environ.get("ADMIN_EMAIL", "")
    pw = os.environ.get("ADMIN_PASSWORD", "")
    if not (base and user and pw):
        print("TRYIT_BASE_URL, ADMIN_EMAIL and ADMIN_PASSWORD must be set", file=sys.stderr)
        return 2
    print("note: each scenario is a real ~1-3 minute on-net call billed to the house space")
    api = Api(base, user, pw)
    if args.target:
        rows = run_one(api, args.target, args.scenario, args.poll, min(args.timeout, 900))
    else:
        subset = [t.strip() for t in (args.targets or "").split(",") if t.strip()] or None
        rows = run_suite(api, subset, not args.no_cross_cutting, args.poll, args.timeout)
    print_table(rows)
    write_reports(rows, Path(args.out), base)
    bad = [r for r in rows if r["status"] in BAD or r["status"] not in TERMINAL]
    if bad:
        print(f"\n{len(bad)} of {len(rows)} run(s) did not pass", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
