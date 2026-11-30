"""JSON + self-contained HTML reports, and the terminal summary."""
from __future__ import annotations

import html
import json
import time

from .runner import total_usage


def build_report(results: list[dict], *, models: dict) -> dict:
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "models": models,
        "passed": all(r["passed"] for r in results),
        "totals": {"runs": len(results),
                   "passed": sum(1 for r in results if r["passed"]),
                   "failed": sum(1 for r in results if not r["passed"])},
        "usage": total_usage(results),
        "results": results,
    }


def write_json(report: dict, path: str) -> None:
    with open(path, "w") as f:
        json.dump(report, f, indent=2, default=str)


def summary_lines(report: dict) -> list[str]:
    lines = []
    for r in report["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        extra = ""
        if r.get("error"):
            extra = f"  error: {r['error']}"
        elif r["failed"]:
            extra = "  failed: " + ", ".join(r["failed"])
        lines.append(f"[{mark}] {r['agent']:<18} {r['scenario']:<32}{extra}")
    t = report["totals"]
    lines.append(f"\n{t['passed']}/{t['runs']} scenario runs passed.")
    total_cost, known = 0.0, True
    for role, u in report["usage"].items():
        cost = "n/a" if u["cost_usd"] is None else f"${u['cost_usd']:.4f}"
        if u["cost_usd"] is None:
            known = False
        else:
            total_cost += u["cost_usd"]
        lines.append(f"  {role:<7} {','.join(u['models']) or '-':<22} calls={u['calls']:<4} "
                     f"in={u['input_tokens']:<8} out={u['output_tokens']:<7} "
                     f"cache_read={u['cache_read_input_tokens']:<8} est={cost}")
    lines.append(f"  estimated total: {'$%.4f' % total_cost if known else 'n/a (unpriced model)'}")
    return lines


_CSS = """
:root{--bg:#fff;--fg:#1b1d21;--muted:#5d6470;--line:#e2e5ea;--pass:#1a7f37;
--fail:#c62828;--na:#8a8f98;--card:#f7f8fa;--tool:#f0f4ff}
@media (prefers-color-scheme:dark){:root{--bg:#121417;--fg:#e8eaed;--muted:#9aa1ab;
--line:#2a2f36;--pass:#4cc26a;--fail:#ff6b6b;--na:#7d838c;--card:#1a1d22;--tool:#1b2233}}
body{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,sans-serif;
margin:0;padding:24px 16px;max-width:1100px;margin:auto}
h1{font-size:22px;margin:0 0 4px}.muted{color:var(--muted)}
table{border-collapse:collapse;width:100%;margin:16px 0}td,th{border-bottom:1px solid var(--line);
padding:6px 8px;text-align:left;vertical-align:top}
.pass{color:var(--pass);font-weight:600}.fail{color:var(--fail);font-weight:600}
.na{color:var(--na)}details{background:var(--card);border:1px solid var(--line);
border-radius:8px;margin:10px 0;padding:8px 12px}summary{cursor:pointer;font-weight:600}
.t{margin:4px 0;padding:4px 8px;border-radius:6px;white-space:pre-wrap;word-break:break-word}
.caller{border-left:3px solid var(--muted)}.agent{border-left:3px solid var(--pass)}
.tool{background:var(--tool);font-family:ui-monospace,monospace;font-size:13px}
.sys{color:var(--muted);font-style:italic}.wrap{overflow-x:auto}
"""


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _transcript_html(transcript: list[dict]) -> str:
    out = []
    for e in transcript:
        role = e.get("role")
        if role == "caller":
            said = f" <span class=muted>(said: {_e(e['said'])})</span>" if "said" in e else ""
            out.append(f"<div class='t caller'><b>Caller:</b> {_e(e['text'])}{said}</div>")
        elif role == "agent":
            step = f" <span class=muted>[{_e(e.get('step'))}]</span>" if e.get("step") else ""
            out.append(f"<div class='t agent'><b>Agent</b>{step}: {_e(e.get('text'))}</div>")
        elif role == "tool":
            out.append(f"<div class='t tool'>{'ERROR ' if e.get('is_error') else ''}"
                       f"{_e(e['name'])}({_e(json.dumps(e.get('args', {})))}) &rarr; "
                       f"{_e(str(e.get('response', ''))[:800])}</div>")
        else:
            out.append(f"<div class='t sys'>{_e(e.get('note'))}</div>")
    return "\n".join(out)


def write_html(report: dict, path: str) -> None:
    t = report["totals"]
    rows = []
    for r in report["results"]:
        cls = "pass" if r["passed"] else "fail"
        rows.append(f"<tr><td class={cls}>{'PASS' if r['passed'] else 'FAIL'}</td>"
                    f"<td>{_e(r['agent'])}</td><td>{_e(r['scenario'])}</td>"
                    f"<td>{_e(', '.join(r['failed']) or r.get('error') or '')}</td></tr>")
    cards = []
    for r in report["results"]:
        crit = []
        for c in r["criteria"]:
            v = c["verdict"]
            cls = {"pass": "pass", "fail": "fail"}.get(v, "na")
            quotes = "".join(f"<div class=muted>&ldquo;{_e(q)}&rdquo;</div>" for q in c["quotes"])
            crit.append(f"<tr><td class={cls}>{_e(v)}</td><td><b>{_e(c['id'])}</b>"
                        f"<div class=muted>{_e(c.get('description'))}</div></td>"
                        f"<td>{_e(c.get('reasoning'))}{quotes}</td></tr>")
        err = f"<p class=fail>{_e(r['error'])}</p>" if r.get("error") else ""
        cards.append(
            f"<details{' open' if not r['passed'] else ''}><summary>"
            f"<span class={'pass' if r['passed'] else 'fail'}>{'PASS' if r['passed'] else 'FAIL'}"
            f"</span> {_e(r['agent'])} / {_e(r['scenario'])}</summary>"
            f"<p class=muted>{_e(r.get('description'))}</p>{err}"
            f"<p>{_e(r.get('judge_summary', ''))}</p>"
            f"<div class=wrap><table><tr><th>Verdict</th><th>Criterion</th><th>Evidence</th></tr>"
            f"{''.join(crit)}</table></div>"
            f"<h4>Transcript</h4>{_transcript_html(r['transcript'])}"
            f"<p class=muted>End state: {_e(json.dumps(r.get('end_state', {}), default=str)[:1500])}</p>"
            f"</details>")
    usage_rows = "".join(
        f"<tr><td>{_e(role)}</td><td>{_e(', '.join(u['models']))}</td><td>{u['calls']}</td>"
        f"<td>{u['input_tokens']}</td><td>{u['output_tokens']}</td>"
        f"<td>{u['cache_read_input_tokens']}</td>"
        f"<td>{'n/a' if u['cost_usd'] is None else '$%.4f' % u['cost_usd']}</td></tr>"
        for role, u in report["usage"].items())
    doc = f"""<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Conversational QA Report</title><style>{_CSS}</style></head><body>
<h1>Conversational QA report</h1>
<p class=muted>{_e(report['generated_at'])} &middot; {t['passed']}/{t['runs']} passed &middot;
models: {_e(json.dumps(report['models']))}</p>
<div class=wrap><table><tr><th></th><th>Agent</th><th>Scenario</th><th>Failures</th></tr>
{''.join(rows)}</table></div>
<h3>Token usage</h3><div class=wrap><table><tr><th>Role</th><th>Models</th><th>Calls</th>
<th>Input</th><th>Output</th><th>Cache read</th><th>Est. cost</th></tr>{usage_rows}</table></div>
{''.join(cards)}
<p class=muted>Simulates the LLM layer with Claude against the agents' real prompts and tool
handlers. It does not exercise the SignalWire platform's own model, ASR or TTS.</p>
</body></html>"""
    with open(path, "w") as f:
        f.write(doc)
