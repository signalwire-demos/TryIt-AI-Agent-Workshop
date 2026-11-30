#!/usr/bin/env python3
"""Upstream drift detector: which ported demos have fallen behind their source?

Most demos under experiences/ and web/apps/ are ports of a repo in the
signalwire-demos GitHub org (every registry entry names it as "source_repo").
Upstream keeps shipping fixes, and without a check nobody notices until a
visitor trips over the old behaviour (for example, blackjack serving 720p
dealer clips after upstream re-cut them at 1080p, or cinebot missing upstream
fixes 2262623, ad5914f and 802629c).

docs/upstream_ports.json is the watch list. Each entry records the upstream
commit we last reviewed ("reviewed_sha") and how upstream paths map onto ours.
This script fetches each upstream (shallow, cached), lists every commit after
reviewed_sha on the default branch, and maps the files those commits touched
onto local paths so the report says "go look at web/apps/blackjack/app.js",
not just "something changed".

Reviewing drift means: read the commits, port what we want, then bump
reviewed_sha to the upstream tip (and say in "notes" what was deliberately
skipped, so the next reviewer does not re-litigate it).

A port of one directory of a bigger repo (Penny lives in the SDK repo under
tutorial/full-guardrails-agent) sets "subdir": only commits touching that
directory count, so every SDK commit does not read as drift.

    python scripts/upstream_drift.py                 # human report
    python scripts/upstream_drift.py --json          # machine report
    python scripts/upstream_drift.py --only cinebot  # one demo
    python scripts/upstream_drift.py --slack-webhook https://hooks.slack...

Exit codes: 0 clean, 1 drift found, 2 an upstream could not be checked (the
repo vanished, the network failed, or reviewed_sha no longer exists upstream
-- i.e. a force-push rewrote the history we reviewed). Stdlib only, so it runs
on a bare CI runner before `pip install`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = ROOT / "docs" / "upstream_ports.json"
DEFAULT_CACHE = Path.home() / ".cache" / "showcase-upstream"

# The first clone is shallow: most upstreams are tiny, but blackjack and
# cinebot carry large media histories and a full clone of every repo every
# night is wasted bandwidth. We only deepen when reviewed_sha is not inside the
# shallow window (see _ensure_commit).
INITIAL_DEPTH = 50
DEEPEN_DEPTH = 500

# Git must never stop to ask for credentials (a renamed/private repo answers an
# anonymous clone with an auth prompt, which hangs CI until the job timeout),
# and LFS media must not be downloaded -- we only need history, not blobs'
# smudged contents.
_GIT_ENV = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_LFS_SKIP_SMUDGE": "1",
    "GIT_ASKPASS": "true",
}


class DriftError(Exception):
    """An upstream could not be checked. Reported per demo, never fatal to the
    run: one dead repo must not hide drift in the other fifteen."""


def _git(repo_dir: Path | None, *args: str, check: bool = True) -> str:
    cmd = ["git"]
    if repo_dir is not None:
        cmd += ["-C", str(repo_dir)]
    cmd += list(args)
    proc = subprocess.run(cmd, capture_output=True, text=True, env=_GIT_ENV,
                          timeout=300)
    if check and proc.returncode != 0:
        raise DriftError(f"git {' '.join(args)} failed: "
                         f"{(proc.stderr or proc.stdout).strip()[-400:]}")
    return proc.stdout


def load_manifest(path: Path) -> dict:
    data = json.loads(Path(path).read_text())
    return data["ports"]


def _cache_name(repo_url: str) -> str:
    """One cache dir per upstream repo. Several demo keys share a repo
    (sidecar/sidecar_customer, pathfinder/pathfinder_ivr, assistant/
    assistant_live), and they should share one fetch too."""
    tail = re.sub(r"\.git$", "", repo_url.rstrip("/"))
    parts = [p for p in re.split(r"[/:]+", tail) if p]
    return re.sub(r"[^A-Za-z0-9._-]", "_", "__".join(parts[-2:]))


def _default_branch(repo_dir: Path) -> str:
    out = _git(repo_dir, "ls-remote", "--symref", "origin", "HEAD")
    m = re.search(r"^ref:\s+refs/heads/(\S+)\s+HEAD", out, re.M)
    if not m:
        raise DriftError("could not determine upstream default branch")
    return m.group(1)


def sync_repo(repo_url: str, cache: Path) -> tuple[Path, str, str]:
    """Clone or refresh the upstream; returns (dir, branch, tip sha).

    Uses a --no-checkout clone: we read history with log/diff only, so there
    is no working tree to keep in sync and no LFS pointer files to smudge.
    """
    repo_dir = cache / _cache_name(repo_url)
    if not (repo_dir / ".git").is_dir():
        cache.mkdir(parents=True, exist_ok=True)
        _git(None, "clone", "--quiet", "--no-checkout",
             f"--depth={INITIAL_DEPTH}", repo_url, str(repo_dir))
    else:
        # Upstream URL may have been edited in the manifest since last run.
        _git(repo_dir, "remote", "set-url", "origin", repo_url)
    branch = _default_branch(repo_dir)
    ref = f"refs/remotes/origin/{branch}"
    # --depth on a refresh keeps the cache shallow rather than growing without
    # bound; a previously deepened cache simply stays deeper, which is fine.
    _git(repo_dir, "fetch", "--quiet", f"--depth={INITIAL_DEPTH}", "origin",
         f"+refs/heads/{branch}:{ref}")
    tip = _git(repo_dir, "rev-parse", ref).strip()
    return repo_dir, branch, tip


def _has_commit(repo_dir: Path, sha: str) -> bool:
    return subprocess.run(
        ["git", "-C", str(repo_dir), "cat-file", "-e", f"{sha}^{{commit}}"],
        capture_output=True, env=_GIT_ENV).returncode == 0


def _is_shallow(repo_dir: Path) -> bool:
    return _git(repo_dir, "rev-parse", "--is-shallow-repository").strip() == "true"


def _ensure_commit(repo_dir: Path, branch: str, sha: str) -> str:
    """Make sure reviewed_sha is in local history; returns its full sha.

    A demo that has not been reviewed in months will have more than
    INITIAL_DEPTH commits since reviewed_sha, so it is outside the shallow
    window and `git log reviewed..tip` would fail (or, worse, silently list
    the whole window). Deepen once, then unshallow as a last resort. If it is
    still missing after a full history, upstream rewrote it -- that is an
    error a human must look at, not "no drift".
    """
    refspec = f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
    if not _has_commit(repo_dir, sha):
        _git(repo_dir, "fetch", "--quiet", f"--depth={DEEPEN_DEPTH}",
             "origin", refspec, check=False)
    if not _has_commit(repo_dir, sha) and _is_shallow(repo_dir):
        _git(repo_dir, "fetch", "--quiet", "--unshallow", "origin", refspec,
             check=False)
    if not _has_commit(repo_dir, sha):
        raise DriftError(
            f"reviewed_sha {sha} not found in upstream {branch} history "
            "(force-push or typo?)")
    return _git(repo_dir, "rev-parse", f"{sha}^{{commit}}").strip()


def map_path(upstream_path: str, paths: dict[str, str]) -> str | None:
    """Longest-prefix match of an upstream file onto our tree.

    Prefixes are matched on path-segment boundaries ("web" must not claim
    "webhooks.py"); an exact-file key maps that one file. "" is a catch-all.
    """
    best = None
    for prefix, local in paths.items():
        p = prefix.rstrip("/")
        if p == "":
            hit, rest = True, upstream_path
        elif upstream_path == p:
            hit, rest = True, ""
        elif upstream_path.startswith(p + "/"):
            hit, rest = True, upstream_path[len(p) + 1:]
        else:
            hit = False
        if hit and (best is None or len(p) > best[0]):
            best = (len(p), local, rest)
    if best is None:
        return None
    _, local, rest = best
    if local is None:  # explicitly "exists upstream, deliberately not ported"
        return None
    if not rest:
        return local
    return f"{local.rstrip('/')}/{rest}" if local else rest


def check_port(key: str, entry: dict, cache: Path, synced: dict) -> dict:
    """Report for one manifest entry. `synced` memoises sync_repo per URL."""
    report = {
        "key": key,
        "repo": entry["repo"],
        "reviewed_sha": entry.get("reviewed_sha"),
        "status": "clean",
        "tip_sha": None,
        "branch": None,
        "commits": [],
        "files": [],
        "error": None,
    }
    try:
        url = entry["repo"]
        if url not in synced:
            try:
                synced[url] = sync_repo(url, cache)
            except DriftError as e:
                synced[url] = e
        if isinstance(synced[url], DriftError):
            raise synced[url]
        repo_dir, branch, tip = synced[url]
        report["tip_sha"], report["branch"] = tip, branch
        reviewed = entry.get("reviewed_sha")
        if not reviewed:
            # Nobody has ever reviewed this port. That is drift by
            # definition -- we cannot claim to be current with something we
            # never compared against.
            report["status"] = "unreviewed"
            return report
        reviewed = _ensure_commit(repo_dir, branch, reviewed)
        report["reviewed_sha"] = reviewed
        # Commits after reviewed_sha that a reviewer already dealt with:
        # declined on purpose (blackjack's voice picker and themes) or
        # ported out of order. The second case is real: blackjack's 1080p
        # loops (ee682dc) landed on a side branch merged AFTER c688ac6, so
        # `c688ac6..tip` still lists it even though it is already ported. Without
        # this list those commits page the channel every night forever, and
        # a nightly that is always red is a nightly nobody reads.
        declined = [d.lower() for d in (entry.get("accounted_for") or {})]
        scope = ["--", entry["subdir"]] if entry.get("subdir") else []
        log = _git(repo_dir, "log", "--no-merges",
                   "--format=%H%x1f%aI%x1f%an%x1f%s", f"{reviewed}..{tip}",
                   *scope)
        changed: set[str] = set()
        for line in log.splitlines():
            sha, date, author, subject = line.split("\x1f", 3)
            if any(sha.startswith(d) for d in declined):
                continue
            report["commits"].append({"sha": sha, "date": date,
                                      "author": author, "subject": subject})
            # Files come from the surviving commits, not from a blanket
            # `diff reviewed tip`, so a declined commit's files do not leak
            # back into the report. Merge commits are skipped (--no-merges):
            # their content is already in the commits they merge.
            names = _git(repo_dir, "diff-tree", "--no-commit-id",
                         "--name-only", "-r", sha, *scope)
            changed.update(filter(None, names.splitlines()))
        paths = entry.get("paths") or {}
        report["files"] = [{"upstream": f, "local": map_path(f, paths)}
                           for f in sorted(changed)]
        if report["commits"]:
            report["status"] = "drift"
    except DriftError as e:
        report["status"] = "error"
        report["error"] = str(e)
    return report


def run(manifest: dict, cache: Path, only: list[str] | None = None) -> list[dict]:
    keys = list(manifest)
    if only:
        unknown = [k for k in only if k not in manifest]
        if unknown:
            raise SystemExit(f"unknown demo key(s): {', '.join(unknown)} "
                             f"(known: {', '.join(keys)})")
        keys = [k for k in keys if k in only]
    synced: dict = {}
    reports = []
    for key in keys:
        entry = manifest[key]
        # Link-outs (veronica, postpromptviewer, ...) are listed so the
        # coverage test can prove nothing was forgotten, but there is no
        # local copy to fall behind.
        if entry.get("track") is False:
            continue
        reports.append(check_port(key, entry, cache, synced))
    return reports


def _compare_url(r: dict) -> str | None:
    m = re.match(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", r["repo"])
    if not m or not r.get("tip_sha"):
        return None
    if r.get("reviewed_sha"):
        return (f"https://github.com/{m.group(1)}/compare/"
                f"{r['reviewed_sha'][:12]}...{r['tip_sha'][:12]}")
    return f"https://github.com/{m.group(1)}/commits/{r['tip_sha'][:12]}"


def format_text(reports: list[dict]) -> str:
    out = []
    for r in reports:
        if r["status"] == "clean":
            out.append(f"ok     {r['key']}  (at {r['tip_sha'][:7]})")
            continue
        if r["status"] == "error":
            out.append(f"ERROR  {r['key']}  {r['repo']}\n       {r['error']}")
            continue
        if r["status"] == "unreviewed":
            out.append(f"DRIFT  {r['key']}  never reviewed; upstream tip "
                       f"{r['tip_sha'][:7]} -- set reviewed_sha after a review")
            continue
        out.append(f"DRIFT  {r['key']}  {len(r['commits'])} new commit(s) "
                   f"since {r['reviewed_sha'][:7]} on {r['branch']}")
        url = _compare_url(r)
        if url:
            out.append(f"       {url}")
        for c in r["commits"]:
            out.append(f"       {c['sha'][:7]} {c['date'][:10]} "
                       f"{c['author']}: {c['subject']}")
        for f in r["files"]:
            local = f["local"] or "(no local mapping)"
            out.append(f"         {f['upstream']}  ->  {local}")
    return "\n".join(out)


def format_slack(reports: list[dict]) -> str | None:
    """Concise: one line per drifting demo, a compare link, the newest
    subject. Full detail lives in the CI log / issue, not in the channel."""
    bad = [r for r in reports if r["status"] != "clean"]
    if not bad:
        return None
    lines = [f":warning: Upstream drift in {len(bad)} ported demo(s)"]
    for r in bad:
        if r["status"] == "error":
            lines.append(f"• *{r['key']}*: check failed — {r['error'][:200]}")
        elif r["status"] == "unreviewed":
            lines.append(f"• *{r['key']}*: never reviewed (no reviewed_sha)")
        else:
            newest = r["commits"][0]["subject"] if r["commits"] else "history changed"
            url = _compare_url(r)
            link = f" <{url}|compare>" if url else ""
            lines.append(f"• *{r['key']}*: {len(r['commits'])} new commit(s), "
                         f"latest “{newest[:80]}”{link}")
    return "\n".join(lines)


def post_slack(webhook: str, text: str) -> None:
    req = urllib.request.Request(
        webhook, data=json.dumps({"text": text}).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        resp.read()


def exit_code(reports: list[dict]) -> int:
    if any(r["status"] == "error" for r in reports):
        return 2
    if any(r["status"] in ("drift", "unreviewed") for r in reports):
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE,
                    help=f"clone cache (default {DEFAULT_CACHE})")
    ap.add_argument("--only", action="append", metavar="KEY",
                    help="check only this demo key (repeatable)")
    ap.add_argument("--json", action="store_true", help="machine output")
    ap.add_argument("--slack-webhook",
                    default=os.environ.get("SLACK_WEBHOOK_URL") or None,
                    help="post a summary here when drift exists "
                         "(default: $SLACK_WEBHOOK_URL)")
    args = ap.parse_args(argv)

    reports = run(load_manifest(args.manifest), args.cache.expanduser(),
                  args.only)
    code = exit_code(reports)
    if args.json:
        print(json.dumps({"drift": code != 0, "exit_code": code,
                          "reports": reports}, indent=2))
    else:
        print(format_text(reports))
    # An empty string (unset GitHub secret expands to "") means "no Slack".
    if args.slack_webhook:
        text = format_slack(reports)
        if text:
            try:
                post_slack(args.slack_webhook, text)
            except Exception as e:  # never let Slack mask the drift result
                print(f"slack post failed: {e}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
