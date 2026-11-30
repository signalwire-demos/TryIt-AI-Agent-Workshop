#!/usr/bin/env python3
"""Score the "Ask SignalWire" knowledge search against knowledge/eval_questions.json.

    python scripts/eval_knowledge.py            # summary plus every miss
    python scripts/eval_knowledge.py --json     # machine-readable

answerable: does a page that answers the question come back first (hit@1),
or in the three excerpts the guide reads (hit@3), with enough coverage to
pass the guide's gate (coverage >= MIN_COVERAGE)?
off_topic: does the gate turn the question away, so the guide says it has no
documented answer instead of improvising from an unrelated page?

This scores retrieval only, with no model and no network, so it runs in CI.
Whether the model then answers well from the excerpts takes a real call, or
the qa/converse scenarios.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from knowledge import default_kb  # noqa: E402

QUESTIONS = ROOT / "knowledge" / "eval_questions.json"
MIN_COVERAGE = 0.6   # the coverage gate the retired signalwire_knowledge skill used


def evaluate(path: Path = QUESTIONS) -> dict:
    data = json.loads(path.read_text())
    kb = default_kb()
    rows, hit1, hit3 = [], 0, 0
    for item in data["answerable"]:
        hits = [h for h in kb.search(item["q"], 3) if h["coverage"] >= MIN_COVERAGE]
        ranks = [i for i, h in enumerate(hits) if any(e in h["url"] for e in item["expect"])]
        rank = ranks[0] + 1 if ranks else None
        hit1 += rank == 1
        hit3 += rank is not None
        rows.append({"q": item["q"], "rank": rank, "got": [h["url"] for h in hits]})
    rejected = []
    for q in data["off_topic"]:
        hits = [h for h in kb.search(q, 3) if h["coverage"] >= MIN_COVERAGE]
        rejected.append({"q": q, "rejected": not hits, "got": [h["url"] for h in hits]})
    n = len(rows) or 1
    return {
        "answerable": len(rows),
        "hit_at_1": round(hit1 / n, 3),
        "hit_at_3": round(hit3 / n, 3),
        "off_topic_rejected": round(sum(r["rejected"] for r in rejected) / (len(rejected) or 1), 3),
        "misses": [r for r in rows if r["rank"] is None],
        "off_topic_leaks": [r for r in rejected if not r["rejected"]],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    r = evaluate()
    if args.json:
        print(json.dumps(r, indent=2))
        return 0
    print(f"answerable {r['answerable']}: hit@1 {r['hit_at_1']:.0%}, hit@3 {r['hit_at_3']:.0%}")
    print(f"off-topic turned away: {r['off_topic_rejected']:.0%}")
    for m in r["misses"]:
        print(f"MISS  {m['q']}\n      got {m['got']}")
    for m in r["off_topic_leaks"]:
        print(f"LEAK  {m['q']}\n      got {m['got']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
