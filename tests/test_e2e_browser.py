"""Runs the Playwright browser suite in tests/e2e from plain `pytest`.

The suite (UI->agent dial contract + visual regression) needs node and a
Chromium build. Neither is a Python dependency, so this skips -- never fails
-- when they are missing: `pytest` alone must keep working for anyone
without node. See tests/e2e/README.md to set it up.

Set E2E_SKIP=1 to skip it deliberately (it starts its own server and takes
about half a minute).
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

E2E = Path(__file__).resolve().parent / "e2e"
PW_TEST = E2E / "node_modules" / "@playwright" / "test"


def _env():
    env = dict(os.environ)
    # The server under test must run on THIS interpreter: it is the one with
    # requirements.txt installed.
    env.setdefault("E2E_PYTHON", sys.executable)
    if "PLAYWRIGHT_BROWSERS_PATH" not in env and Path("/opt/pw-browsers").is_dir():
        env["PLAYWRIGHT_BROWSERS_PATH"] = "/opt/pw-browsers"
    return env


def _chromium_path(env):
    """Where @playwright/test expects Chromium, or None if it is not there."""
    try:
        out = subprocess.run(
            ["node", "-e",
             "process.stdout.write(require('@playwright/test').chromium.executablePath())"],
            cwd=E2E, env=env, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    path = out.stdout.strip()
    return path if out.returncode == 0 and path and Path(path).exists() else None


def test_playwright_e2e_suite():
    if os.environ.get("E2E_SKIP"):
        pytest.skip("E2E_SKIP is set")
    if not shutil.which("node") or not shutil.which("npx"):
        pytest.skip("node/npx not installed")
    if not PW_TEST.is_dir():
        pytest.skip("tests/e2e/node_modules missing: run `npm ci` in tests/e2e")
    env = _env()
    if not _chromium_path(env):
        pytest.skip("Playwright Chromium missing: run `npx playwright install chromium` in tests/e2e")

    proc = subprocess.run(
        ["npx", "playwright", "test", "--reporter=line"],
        cwd=E2E, env=env, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        tail = "\n".join((proc.stdout + "\n" + proc.stderr).splitlines()[-120:])
        pytest.fail("Playwright e2e suite failed (report: tests/e2e/playwright-report)\n" + tail,
                    pytrace=False)
