#!/usr/bin/env python3
"""CDN script drift: are the browser libraries the pages pin behind npm?

Every third-party <script> the site loads names an exact version and carries a
subresource-integrity hash (tests/test_cdn_integrity.py enforces that), so a
new release never reaches visitors by itself. The cost is that nobody notices
when one ships. This script finds every pinned package in templates/ and web/,
asks the npm registry for its `latest` dist-tag, and reports the ones behind.

By default it only reports. With --update it also does the mechanical half of
an upgrade: for each package behind npm it downloads the new file, computes
its sha384, and rewrites every page (and docs/browser_sdk.json, resetting
live_verified) from the old version and hash to the new ones. The nightly job
turns that into a pull request; a person merges it after CI and test calls.

    python scripts/cdn_drift.py                    # human report
    python scripts/cdn_drift.py --json             # machine report
    python scripts/cdn_drift.py --slack-webhook https://hooks.slack...
    python scripts/cdn_drift.py --update [PKG ...] # rewrite pins to latest

Exit codes: 0 all current, 1 something is behind, 2 the registry could not be
checked. Stdlib only, so it runs on a bare runner before `pip install`.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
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


SDK_RECORD = REPO / "docs" / "browser_sdk.json"


def sri(url: str, timeout: int = 60) -> str:
    """sha384 integrity of the file a URL serves (after redirects)."""
    req = urllib.request.Request(url, headers={"User-Agent": "cdn-drift"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise OSError(f"{url} answered {resp.status}")
        body = resp.read()
    return "sha384-" + base64.b64encode(hashlib.sha384(body).digest()).decode()


def _files_with(root: Path, needle: str) -> list[Path]:
    out = []
    for top in SCAN:
        for path in sorted((root / top).rglob("*")):
            if path.suffix in SUFFIXES and path.is_file() and needle in path.read_text(errors="replace"):
                out.append(path)
    return out


def update(reports: list[dict], only: set[str] | None = None,
           root: Path = REPO, fetch_sri=sri) -> list[dict]:
    """Rewrite every behind package's pins to npm's latest. Returns what moved.

    Each distinct pinned URL is moved separately: its old hash is computed
    from the old URL (the tests guarantee pages carry exactly that hash), the
    new file is downloaded and hashed, then both strings are replaced in every
    file. A package whose new file cannot be fetched is left untouched.
    """
    moved = []
    for r in reports:
        if r["status"] not in ("behind", "mixed") or not r.get("latest"):
            continue
        if only and r["package"] not in only:
            continue
        pkg, new = r["package"], r["latest"]
        urls = set()
        for top in SCAN:
            for path in (root / top).rglob("*"):
                if path.suffix in SUFFIXES and path.is_file():
                    for m in re.finditer(r"https://(?:cdn\.jsdelivr\.net/npm|cdn\.signalwire\.com)/"
                                         + re.escape(pkg) + r"@([0-9][0-9A-Za-z.+-]*)/[^\"' )]+",
                                         path.read_text(errors="replace")):
                        if m.group(1) != new:
                            urls.add((m.group(0), m.group(1)))
        for old_url, old_ver in sorted(urls):
            new_url = old_url.replace(f"{pkg}@{old_ver}/", f"{pkg}@{new}/")
            try:
                old_sri, new_sri = fetch_sri(old_url), fetch_sri(new_url)
            except (urllib.error.URLError, OSError) as exc:
                moved.append({"package": pkg, "from": old_ver, "to": new, "url": new_url,
                              "error": str(exc)})
                continue
            touched = []
            for path in _files_with(root, old_url):
                text = path.read_text()
                path.write_text(text.replace(old_url, new_url).replace(old_sri, new_sri))
                touched.append(str(path.relative_to(root)))
            record = root / "docs" / "browser_sdk.json"
            if record.exists():
                rec = json.loads(record.read_text())
                if rec.get("url") == old_url:
                    rec.update(version=new, url=new_url, integrity=new_sri, live_verified=None)
                    record.write_text(json.dumps(rec, indent=2) + "\n")
                    touched.append(str(record.relative_to(root)))
            major = old_ver.split(".")[0] != new.split(".")[0]
            moved.append({"package": pkg, "from": old_ver, "to": new, "url": new_url,
                          "integrity": new_sri, "major": major, "files": touched})
    return moved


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
    ap.add_argument("--update", nargs="*", metavar="PKG", default=None,
                    help="rewrite pins to npm latest (all behind packages, or just these)")
    args = ap.parse_args()

    reports = check(find_pins())
    if args.update is not None:
        moved = update(reports, set(args.update) or None)
        print(json.dumps({"moved": moved}, indent=2))
        return 2 if any("error" in m for m in moved) else 0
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
