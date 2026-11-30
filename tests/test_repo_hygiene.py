"""Guards on what .gitignore actually excludes.

A `.env.bak.<sha>` holding live credentials (SIGNALWIRE_TOKEN, ADMIN_PASSWORD,
SWML_BASIC_AUTH_PASSWORD, POSTPROMPT_AUTH_PASSWORD) was created during a
session and was NOT ignored: the rule was `*.bak`, which only matches names
ending in .bak, and `.env`, which only matches that exact name. `git add -A`
would have staged it. These tests pin the patterns so that cannot recur.
"""
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _ignored(relpath):
    """True if git would ignore `relpath`. Uses --no-index so the answer does
    not depend on whether the file exists or is already tracked."""
    proc = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", relpath],
        cwd=REPO, capture_output=True)
    return proc.returncode == 0


def test_env_backups_are_ignored():
    for name in (".env",
                 ".env.bak",
                 ".env.bak.d3df895",   # the real filename that slipped through
                 ".env.backup",
                 ".env.local",
                 ".env.save"):
        assert _ignored(name), f"{name} would be staged by `git add -A`"


def test_env_example_stays_tracked():
    """The ignore rule must not be so broad it swallows the one env file that
    belongs in the repo."""
    assert not _ignored(".env.example")
    assert (REPO / ".env.example").exists()
    tracked = subprocess.run(["git", "ls-files", ".env.example"],
                             cwd=REPO, capture_output=True, text=True).stdout
    assert ".env.example" in tracked


def test_suffixed_backups_are_ignored():
    for name in ("app.py.bak", "app.py.bak.2", "config.py.orig"):
        assert _ignored(name), f"{name} would be staged by `git add -A`"


def test_browser_session_junk_is_ignored():
    assert _ignored(".playwright-mcp/trace.zip")
