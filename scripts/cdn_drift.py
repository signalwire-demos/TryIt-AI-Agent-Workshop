#!/usr/bin/env python3
"""CDN script drift: are the browser libraries the pages pin behind npm?

Every third-party <script> the site loads names an exact version and carries a
subresource-integrity hash (tests/test_cdn_integrity.py enforces that), so a
new release never reaches visitors by itself. The cost is that nobody notices
when one ships. This script finds every pinned package in templates/ and web/,
asks the npm registry for its `latest` dist-tag, and reports the ones behind.

It never edits anything. Upgrading is a deliberate change: bump the version,
recompute the hash (see the docstring of tests/test_cdn_integrity.py), make a
test call, merge.

    python scripts/cdn_drift.py                    # human report
    python scripts/cdn_drift.py --json             # machine report
    python scripts/cdn_drift.py --slack-webhook https://hooks.slack...

Exit codes: 0 all current, 1 something is behind, 2 the registry could not be
checked. Stdlib only, so it runs on a bare runner before `pip install`.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCAN = ("templates", "web")
SUFFIXES = {".html", ".js"}

# cdn.jsdelivr.net/npm/<pkg>@<ver>/...  and  cdn.signalwire.com/<pkg>@<ver>/...
# (cdn.signalwire.com serves npm packages; @signalwire/client there is the npm
# package of that name). Scoped names keep their leading @.
_PIN = re.compile(
    r"https://(?:cdn\.jsdelivr\.net/npm|cdn\.signalwire\.com)/"
    r"((?:@[a-z0-9._-]+/)?[a-z0-9._-]+)@([0-9][0-9A-Za-z.+-]*)/")


def find_pins(root: Path = REPO) -> dict[str, dict]:
    """package -> {"versions": {version: [files]}}"""
    pins: dict[str, dict] = {}
    for top in SCAN:
        for path in sorted((root / top).rglob("*")):
            if path.suffix not in SUFFIXES or not path.is_file():
                continue
            text = path.read_text(errors="replace")
            for pkg, ver in _PIN.findall(text):
                files = pins.setdefault(pkg, {"versions": {}})["versions"].setdefault(ver, [])
                rel = str(path.relative_to(root))
                if rel not in files:
                    files.append(rel)
    return pins


def latest(pkg: str, timeout: int = 20) -> tuple[str, str]:
    """(latest version, its publish date) from the npm registry."""
    url = "https://registry.npmjs.org/" + urllib.parse.quote(pkg, safe="@")
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    ver = data["dist-tags"]["latest"]
    return ver, (data.get("time") or {}).get(ver, "")[:10]


def _key(v: str) -> tuple:
    """Sortable version key; a pre-release sorts below its release."""
    core, _, pre = v.partition("-")
    nums = tuple(int(x) if x.isdigit() else 0 for x in core.split("."))
    return nums + ((1,) if not pre else (0, pre))


def check(pins: dict[str, dict], lookup=latest) -> list[dict]:
    reports = []
    for pkg in sorted(pins):
        versions = sorted(pins[pkg]["versions"], key=_key)
        files = sorted({f for fs in pins[pkg]["versions"].values() for f in fs})
        try:
            newest, date = lookup(pkg)
        except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
            reports.append({"package": pkg, "pinned": versions, "latest": None,
                            "status": "error", "error": str(exc), "files": files})
            continue
        behind = [v for v in versions if _key(v) < _key(newest)]
        status = "behind" if behind else "current"
        if len(versions) > 1:
            status = "mixed" if not behind else "behind"
        reports.append({"package": pkg, "pinned": versions, "latest": newest,
                        "latest_date": date, "status": status, "files": files})
    return reports


def format_text(reports: list[dict]) -> str:
    lines = []
    for r in reports:
        pinned = ", ".join(r["pinned"])
        if r["status"] == "error":
            lines.append(f"error   {r['package']}  pinned {pinned}: {r['error']}")
        else:
            lines.append(f"{r['status']:7} {r['package']}  pinned {pinned}  "
                         f"latest {r['latest']} ({r['latest_date']})")
    return "\n".join(lines)


def format_slack(reports: list[dict]) -> str | None:
    bad = [r for r in reports if r["status"] != "current"]
    if not bad:
        return None
    out = ["*tryit: CDN scripts behind npm* (nothing upgrades on its own)"]
    for r in bad:
        if r["status"] == "error":
            out.append(f"• `{r['package']}`: could not check ({r['error']})")
        else:
            out.append(f"• `{r['package']}` pinned {', '.join(r['pinned'])}, "
                       f"latest {r['latest']} ({r['latest_date']})")
    return "\n".join(out)


def post_slack(webhook: str, text: str) -> None:
    body = json.dumps({"text": text}).encode()
    req = urllib.request.Request(webhook, data=body,
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=15).read()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    ap.add_argument("--slack-webhook", default="",
                    help="post a summary when something is behind (empty: skip)")
    args = ap.parse_args()

    reports = check(find_pins())
    if args.json:
        print(json.dumps({"reports": reports}, indent=2))
    else:
        print(format_text(reports))

    if args.slack_webhook:
        text = format_slack(reports)
        if text:
            try:
                post_slack(args.slack_webhook, text)
            except (urllib.error.URLError, OSError) as e:
                print(f"slack post failed: {e}", file=sys.stderr)

    if any(r["status"] == "error" for r in reports):
        return 2
    return 1 if any(r["status"] in ("behind", "mixed") for r in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
