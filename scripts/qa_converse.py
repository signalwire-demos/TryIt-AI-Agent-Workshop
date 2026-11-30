#!/usr/bin/env python3
"""Automated conversational QA: Claude calls each demo agent and grades it.

    python scripts/qa_converse.py --agent guacamole --scenario happy
    python scripts/qa_converse.py --all --out qa-report.json --html qa-report.html
    python scripts/qa_converse.py --list

Needs ANTHROPIC_API_KEY (or another Anthropic credential) and
`pip install -r requirements-qa.txt`. Exits 1 if any criterion fails.
See qa/converse/README.md.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv: list[str] | None = None) -> int:
    from qa.converse import llm
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--agent", help="agent key (registry key or workshop-<slug>)")
    p.add_argument("--scenario", help="scenario id, name, or tag (e.g. happy)")
    p.add_argument("--all", action="store_true", help="run every scenario")
    p.add_argument("--list", action="store_true", help="list scenarios and exit")
    p.add_argument("--max-turns", type=int, help="override caller turns per scenario")
    p.add_argument("--asr-seed", type=int, help="override every scenario's ASR seed")
    p.add_argument("--no-judge", action="store_true",
                   help="skip the judge (deterministic checks only; cheaper)")
    p.add_argument("--out", help="write the JSON report here")
    p.add_argument("--html", help="write the HTML report here")
    p.add_argument("--judge-model", default=None,
                   help=f"default ${llm.ENV_JUDGE_MODEL} or {llm.DEFAULT_JUDGE_MODEL}")
    p.add_argument("--caller-model", default=None,
                   help=f"default ${llm.ENV_CALLER_MODEL} or {llm.DEFAULT_CALLER_MODEL}")
    p.add_argument("--agent-model", default=None,
                   help=f"default ${llm.ENV_AGENT_MODEL} or {llm.DEFAULT_AGENT_MODEL}")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    if not args.verbose:
        # The SDK logs every agent boot at INFO; keep the summary readable.
        logging.disable(logging.WARNING)
        os.environ.setdefault("SIGNALWIRE_LOG_LEVEL", "error")

    from qa.converse import agents, scenarios
    from qa.converse.report import build_report, summary_lines, write_html, write_json
    from qa.converse.runner import run_scenario

    agents.ensure_sandbox_env()
    all_scenarios = scenarios.load_all()
    if args.list:
        for sc in all_scenarios:
            t = scenarios.targets(sc)
            print(f"{sc['id']:<34} name={sc['name']:<22} agents={t if t == '*' else ','.join(t)}")
        return 0
    if not (args.all or args.agent or args.scenario):
        p.error("pass --agent and/or --scenario, or --all")

    runs = scenarios.plan(all_scenarios, agent=args.agent,
                          selector=None if args.all and not args.scenario else args.scenario,
                          live_agents=agents.live_agent_keys())
    if not runs:
        print("No scenario matches that selection (see --list).", file=sys.stderr)
        return 2

    models = {"agent": args.agent_model or llm.agent_model(),
              "caller": args.caller_model or llm.caller_model(),
              "judge": None if args.no_judge else (args.judge_model or llm.judge_model())}
    client = llm.make_client()
    results = []
    for i, (sc, agent_key) in enumerate(runs, 1):
        print(f"[{i}/{len(runs)}] {agent_key} / {sc['id']} ...", flush=True)
        r = run_scenario(sc, agent_key, client=client, agent_model=models["agent"],
                         caller_model=models["caller"], judge_model=models["judge"],
                         max_turns=args.max_turns, asr_seed=args.asr_seed,
                         judge=not args.no_judge)
        results.append(r)
        print(f"      {'PASS' if r['passed'] else 'FAIL'}"
              + (f" ({', '.join(r['failed'])})" if r["failed"] else "")
              + (f" error: {r['error']}" if r.get("error") else ""), flush=True)

    report = build_report(results, models=models)
    if args.out:
        write_json(report, args.out)
    if args.html:
        write_html(report, args.html)
    print("\n".join(summary_lines(report)))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
