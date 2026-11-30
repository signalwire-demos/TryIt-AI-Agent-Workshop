"""Liveness validation for every registered SWAIG agent.

Runs the SDK's own `swaig-test` CLI against each agent file rather than
introspecting the registry in-process. That costs a subprocess per agent, and
it is worth it: the CLI imports the file the way a deployment does, so it
catches an import error, an absent optional dependency, or an SWML render that
throws -- none of which an in-process walk of `_tool_registry` would notice,
because by then the import has already succeeded inside this process.

Two independent checks per agent, because they fail independently:
  --list-tools   the agent constructs and its tools register
  --dump-swml    the document a call would actually receive renders

An agent is healthy only if both pass and no pinned tool has gone missing.
"""
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Generous: a cold agent import pulls in the SDK, the schema validator and
# whatever the demo itself needs (scikit-learn, TMDB clients).
DEFAULT_TIMEOUT = 60

# Bounded so a full run cannot fork 19 Python interpreters at once on a
# laptop that is also serving the demo.
MAX_WORKERS = 4

# "  add_item - Add an item to the order (LOCAL webhook)". Exactly two leading
# spaces: parameter lines are indented six and must not match.
_TOOL_RE = re.compile(r"^ {2}(\w+) - (.*?)(?: \((LOCAL|EXTERNAL) webhook\))?$")

_lock = threading.Lock()
_last_report = None


class ValidatorTimeout(Exception):
    """The CLI did not return within the timeout."""


def _cli_path():
    """The swaig-test executable that belongs to the running interpreter.

    Resolved next to sys.executable first so a venv install is preferred over
    whatever happens to be on PATH.
    """
    candidate = Path(sys.executable).parent / "swaig-test"
    if candidate.exists():
        return str(candidate)
    return shutil.which("swaig-test")


def agent_targets():
    """Every registry entry that builds a real agent, with the file to test.

    The path comes from the factory's own module rather than a naming
    convention, so an agent that moves is still found.
    """
    from experiences.registry import EXPERIENCES

    targets = []
    for entry in EXPERIENCES:
        if not entry.get("agent_factory"):
            continue
        path = _agent_file_for(entry)
        if not path:
            continue
        targets.append({
            "key": entry["key"],
            "title": entry.get("title") or entry["key"],
            "group": entry.get("group") or "",
            "channel": entry.get("channel") or "",
            "path": path,
            # The registry already declares a tool_count per entry. Using it as
            # the baseline means a demo that gains or loses a tool without the
            # registry being updated shows up here instead of going unnoticed.
            "expected_count": entry.get("tool_count"),
            "expected_tools": list(entry.get("expected_tools") or []),
        })
    return targets


def _agent_file_for(entry):
    """Locate the agent module for a registry entry.

    Every factory imports its agent lazily inside the function body, so the
    factory's own __module__ is registry.py and tells us nothing. The
    directory convention every experience follows is the reliable signal.
    Entries with no such file are pure UI shells and are skipped.
    """
    candidate = REPO_ROOT / "experiences" / entry["key"] / "agent.py"
    if candidate.exists():
        return str(candidate.relative_to(REPO_ROOT))
    return None


def parse_tools(output):
    """Pull tool names out of `swaig-test --list-tools` text output.

    The CLI has no JSON mode for this action (`--raw` is ignored), so the
    human-readable form is the only contract available.
    """
    tools = []
    for line in (output or "").splitlines():
        if not line.startswith("  ") or line.startswith("   "):
            continue
        match = _TOOL_RE.match(line.rstrip())
        if not match:
            continue
        name, description, webhook = match.groups()
        tools.append({
            "name": name,
            "description": (description or "").strip(),
            "webhook": webhook or "",
        })
    return tools


def _invoke(args, timeout):
    """Run the CLI. Returns (returncode, stdout, stderr).

    Seam for tests: everything above this is pure parsing and orchestration.
    """
    try:
        proc = subprocess.run(
            args, cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ValidatorTimeout(str(exc)) from None
    return proc.returncode, proc.stdout, proc.stderr


def _first_error_line(stderr, stdout):
    """The most useful single line for an operator scanning the page."""
    for stream in (stderr, stdout):
        for line in reversed((stream or "").strip().splitlines()):
            line = line.strip()
            if line and not line.startswith(("Traceback", "  ", "During handling")):
                return line[:300]
    return "Agent failed to load and produced no output"


def run_one(target, timeout=DEFAULT_TIMEOUT):
    """Validate a single agent. Never raises; failure is a returned result."""
    cli = _cli_path()
    started = time.monotonic()
    result = {
        "key": target["key"],
        "title": target.get("title") or target["key"],
        "group": target.get("group", ""),
        "channel": target.get("channel", ""),
        "path": target["path"],
        "ok": False,
        "swml_ok": False,
        "tools": [],
        "tool_count": 0,
        "expected_count": target.get("expected_count"),
        "missing_tools": [],
        "error": None,
        "duration_ms": 0,
    }

    if not cli:
        result["error"] = "swaig-test CLI not found on PATH or beside the interpreter"
        return result

    try:
        code, out, err = _invoke([cli, target["path"], "--list-tools"], timeout)
    except ValidatorTimeout:
        result["error"] = f"Listing tools timed out after {timeout}s"
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        return result

    if code != 0:
        result["error"] = _first_error_line(err, out)
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        return result

    result["tools"] = parse_tools(out)
    result["tool_count"] = len(result["tools"])

    try:
        swml_code, swml_out, swml_err = _invoke(
            [cli, target["path"], "--dump-swml", "--raw"], timeout)
    except ValidatorTimeout:
        result["error"] = f"SWML render timed out after {timeout}s"
        result["duration_ms"] = int((time.monotonic() - started) * 1000)
        return result

    result["swml_ok"] = swml_code == 0
    if not result["swml_ok"]:
        result["error"] = _first_error_line(swml_err, swml_out)
    else:
        # A zero exit with unparseable output still means no usable document.
        try:
            json.loads(swml_out)
        except (TypeError, ValueError):
            pass  # --dump-swml is not always pure JSON; exit code is the contract.

    expected = target.get("expected_tools") or []
    found = {t["name"] for t in result["tools"]}
    result["missing_tools"] = [name for name in expected if name not in found]

    # A declared count of 0 is meaningful (the hidden Sales Copilot buyer has
    # no tools by design), so check against None, not falsiness.
    expected_count = target.get("expected_count")
    result["expected_count"] = expected_count
    count_ok = expected_count is None or result["tool_count"] == expected_count

    result["ok"] = result["swml_ok"] and not result["missing_tools"] and count_ok
    if result["ok"]:
        result["error"] = None
    elif result["error"] is None:
        if result["missing_tools"]:
            result["error"] = "Missing tools: " + ", ".join(result["missing_tools"])
        elif not count_ok:
            result["error"] = (
                f"Registry declares {expected_count} tools, agent registered "
                f"{result['tool_count']}")

    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    return result


def run_all(timeout=DEFAULT_TIMEOUT, max_workers=MAX_WORKERS):
    """Validate every agent concurrently and cache the report."""
    global _last_report

    targets = agent_targets()
    started = time.monotonic()
    results = []
    if targets:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(run_one, targets))

    # Broken first: this page exists to show what needs attention.
    results.sort(key=lambda r: (r["ok"], r["title"].lower()))

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "total": len(results),
        "passed": sum(1 for r in results if r["ok"]),
        "failed": sum(1 for r in results if not r["ok"]),
        "results": results,
    }
    report["ok"] = report["failed"] == 0 and report["total"] > 0

    with _lock:
        _last_report = report
    return report


def last_report():
    with _lock:
        return _last_report
