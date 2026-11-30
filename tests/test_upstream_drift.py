"""scripts/upstream_drift.py must see upstream fixes we have not ported.

A port can lag its signalwire-demos upstream with nothing wrong in the port
itself (blackjack serving 720p dealer clips after upstream re-cut them at
1080p, cinebot missing upstream fixes). The drift detector is the watcher,
and these tests pin the parts that make it trustworthy:

  * clean really means clean (exit 0), or the nightly cries wolf;
  * a new upstream commit is reported WITH the local file to go look at, and
    exits 1 so CI can open an issue;
  * a reviewed_sha older than the shallow clone window is still found (any
    repo with >50 commits of drift needs this);
  * commits already accounted for (blackjack's declined voice picker/themes,
    its out-of-order 1080p merge) do not keep the nightly red forever;
  * every registry port is in docs/upstream_ports.json, so a newly added
    port cannot silently opt out of being watched.

Fully offline: upstreams are throwaway git repos in tmp_path, cloned over
file:// (a plain path would make git ignore --depth and hard-link instead,
so the shallow/deepen path would never be exercised).
"""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location(
    "upstream_drift", ROOT / "scripts" / "upstream_drift.py")
drift = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drift)

_ENV = {**os.environ,
        "GIT_AUTHOR_NAME": "Upstream Dev", "GIT_AUTHOR_EMAIL": "dev@example.com",
        "GIT_COMMITTER_NAME": "Upstream Dev",
        "GIT_COMMITTER_EMAIL": "dev@example.com",
        # Never read the developer's ~/.gitconfig (signing, hooks, templates).
        "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True, env=_ENV).stdout.strip()


def _commit(repo, path, content, msg):
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(content)
    _git(repo, "add", path)
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def upstream(tmp_path):
    repo = tmp_path / "upstream"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True,
                   env=_ENV)
    _commit(repo, "app.py", "print('v1')\n", "initial agent")
    _commit(repo, "web/app.js", "// v1\n", "initial web app")
    return repo


def _manifest(tmp_path, repo, reviewed, **extra):
    m = tmp_path / "ports.json"
    m.write_text(json.dumps({"ports": {"demo": {
        "repo": f"file://{repo}",
        "reviewed_sha": reviewed,
        "paths": {"app.py": "experiences/demo/agent.py",
                  "web": "web/apps/demo"},
        "notes": "",
        **extra,
    }}}))
    return m


def _run(tmp_path, manifest, *extra, capsys):
    code = drift.main(["--manifest", str(manifest),
                       "--cache", str(tmp_path / "cache"), *extra])
    return code, capsys.readouterr().out


def test_clean_exits_zero(tmp_path, upstream, capsys):
    head = _git(upstream, "rev-parse", "HEAD")
    code, out = _run(tmp_path, _manifest(tmp_path, upstream, head), capsys=capsys)
    assert code == 0, out
    assert out.startswith("ok     demo")


def test_new_commit_is_reported_with_local_path(tmp_path, upstream, capsys):
    reviewed = _git(upstream, "rev-parse", "HEAD")
    new = _commit(upstream, "web/app.js", "// 1080p clips\n",
                  "Use the 1080p dealer loops")
    code, out = _run(tmp_path, _manifest(tmp_path, upstream, reviewed),
                     capsys=capsys)
    assert code == 1, out
    assert "DRIFT  demo  1 new commit(s)" in out
    assert new[:7] in out and "Use the 1080p dealer loops" in out
    assert "web/app.js  ->  web/apps/demo/app.js" in out


def test_json_shape(tmp_path, upstream, capsys):
    reviewed = _git(upstream, "rev-parse", "HEAD")
    new = _commit(upstream, "helpers.py", "x = 1\n", "Add helpers")
    code, out = _run(tmp_path, _manifest(tmp_path, upstream, reviewed),
                     "--json", capsys=capsys)
    assert code == 1
    data = json.loads(out)
    assert data["drift"] is True and data["exit_code"] == 1
    (r,) = data["reports"]
    assert r["key"] == "demo" and r["status"] == "drift"
    assert r["reviewed_sha"] == reviewed and r["tip_sha"] == new
    assert r["branch"] == "main"
    (c,) = r["commits"]
    assert set(c) == {"sha", "date", "author", "subject"}
    assert c["sha"] == new and c["author"] == "Upstream Dev"
    # An upstream file with no mapping is still reported, as local=None:
    # "unmapped" means the manifest needs a line, not that it is irrelevant.
    assert r["files"] == [{"upstream": "helpers.py", "local": None}]


def test_reviewed_sha_older_than_shallow_window_is_found(tmp_path, upstream,
                                                         capsys):
    reviewed = _git(upstream, "rev-parse", "HEAD")
    for i in range(drift.INITIAL_DEPTH + 5):
        _commit(upstream, "app.py", f"print({i})\n", f"tweak {i}")
    code, out = _run(tmp_path, _manifest(tmp_path, upstream, reviewed),
                     "--json", capsys=capsys)
    (r,) = json.loads(out)["reports"]
    assert r["status"] == "drift", r["error"]
    assert len(r["commits"]) == drift.INITIAL_DEPTH + 5
    assert r["files"] == [{"upstream": "app.py",
                           "local": "experiences/demo/agent.py"}]


def test_accounted_for_commits_do_not_count(tmp_path, upstream, capsys):
    reviewed = _git(upstream, "rev-parse", "HEAD")
    skipped = _commit(upstream, "web/themes.css", "a{}\n", "Add themes")
    m = _manifest(tmp_path, upstream, reviewed,
                  accounted_for={skipped[:7]: "declined: themes"})
    code, out = _run(tmp_path, m, capsys=capsys)
    assert code == 0, out


def test_subdir_scopes_drift_to_that_directory(tmp_path, upstream, capsys):
    """Penny is one tutorial directory of the SDK repo: SDK commits elsewhere
    are not drift, a commit inside the directory is."""
    reviewed = _git(upstream, "rev-parse", "HEAD")
    _commit(upstream, "app.py", "print('sdk')\n", "SDK change elsewhere")
    m = _manifest(tmp_path, upstream, reviewed, subdir="web")
    code, out = _run(tmp_path, m, capsys=capsys)
    assert code == 0, out
    new = _commit(upstream, "web/app.js", "// v2\n", "Tutorial change")
    code, out = _run(tmp_path, m, "--json", capsys=capsys)
    (report,) = json.loads(out)["reports"]
    assert code == 1
    assert [c["sha"] for c in report["commits"]] == [new]
    assert [f["upstream"] for f in report["files"]] == ["web/app.js"]


def test_missing_reviewed_sha_is_an_error_not_clean(tmp_path, upstream, capsys):
    """A force-push that drops the reviewed commit must not read as 'clean'."""
    m = _manifest(tmp_path, upstream, "0" * 40)
    code, out = _run(tmp_path, m, capsys=capsys)
    assert code == 2 and "ERROR  demo" in out


def test_only_filter_and_untracked(tmp_path, upstream, capsys):
    head = _git(upstream, "rev-parse", "HEAD")
    m = tmp_path / "ports.json"
    m.write_text(json.dumps({"ports": {
        "a": {"repo": f"file://{upstream}", "reviewed_sha": head, "paths": {}},
        "b": {"repo": f"file://{upstream}", "reviewed_sha": head, "paths": {}},
        "linkout": {"repo": "file:///nonexistent", "reviewed_sha": None,
                    "track": False, "paths": {}},
    }}))
    code, out = _run(tmp_path, m, "--only", "b", capsys=capsys)
    assert code == 0 and "b" in out and "ok     a" not in out
    code, out = _run(tmp_path, m, capsys=capsys)
    assert code == 0 and "linkout" not in out


def test_map_path_longest_prefix_on_segment_boundary():
    paths = {"web": "web/apps/x", "web/assets": "web/apps/x/img",
             "app.py": "experiences/x/agent.py", "docs": None}
    assert drift.map_path("web/a.js", paths) == "web/apps/x/a.js"
    assert drift.map_path("web/assets/p.png", paths) == "web/apps/x/img/p.png"
    assert drift.map_path("app.py", paths) == "experiences/x/agent.py"
    assert drift.map_path("webhooks.py", paths) is None
    assert drift.map_path("docs/readme.md", paths) is None


def test_slack_summary_is_concise():
    reports = [
        {"key": "ok", "status": "clean", "repo": "", "commits": []},
        {"key": "blackjack", "status": "drift",
         "repo": "https://github.com/signalwire-demos/blackjack",
         "reviewed_sha": "a" * 40, "tip_sha": "b" * 40,
         "commits": [{"sha": "b" * 40, "subject": "1080p loops"}]},
    ]
    text = drift.format_slack(reports)
    assert "blackjack" in text and "1080p loops" in text and "ok*" not in text
    assert "compare/aaaaaaaaaaaa...bbbbbbbbbbbb" in text
    assert drift.format_slack(reports[:1]) is None


def test_manifest_covers_every_signalwire_demos_port():
    """Adding a registry entry with a signalwire-demos source_repo must add it
    to the watch list too -- otherwise that port lags upstream unseen, which
    is exactly how blackjack and cinebot fell behind."""
    from experiences.registry import EXPERIENCES
    ports = drift.load_manifest(drift.DEFAULT_MANIFEST)
    missing, wrong_repo = [], []
    for e in EXPERIENCES:
        src = (e.get("source_repo") or "").rstrip("/")
        if "github.com/signalwire-demos/" not in src:
            continue
        if e["key"] not in ports:
            missing.append(e["key"])
        elif ports[e["key"]]["repo"].rstrip("/") != src:
            wrong_repo.append(e["key"])
    assert not missing, f"add to docs/upstream_ports.json: {missing}"
    assert not wrong_repo, f"manifest repo != registry source_repo: {wrong_repo}"


def test_manifest_entries_are_well_formed():
    for key, e in drift.load_manifest(drift.DEFAULT_MANIFEST).items():
        # signalwire-python hosts the tutorial agents (Penny); a port of one
        # directory of it must scope itself with "subdir".
        assert (e["repo"].startswith("https://github.com/signalwire-demos/")
                or (e["repo"] == "https://github.com/signalwire/signalwire-python"
                    and e.get("subdir"))), key
        sha = e.get("reviewed_sha")
        # Full shas only: an abbreviated sha can become ambiguous as upstream
        # grows, and the shallow-window check needs an exact object name.
        assert sha is None or (len(sha) == 40 and int(sha, 16) >= 0), key
        assert isinstance(e.get("paths"), dict), key
        for s in e.get("accounted_for", {}):
            assert len(s) == 40, (key, s)
