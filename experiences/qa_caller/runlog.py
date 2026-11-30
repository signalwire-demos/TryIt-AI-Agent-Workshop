"""In-process log for live voice QA runs (one QA caller call per run).

Same reasoning as experiences/pathfinder/runlog.py: both legs of a QA call are
agents, so there is no connected client for `swml_user_event` to reach. The QA
caller's SWAIG handlers and its post-prompt webhook are served by this process,
so observations are recorded here under the run's job_id and the admin API
polls them.

A run's lifecycle:

    dialing -> connected -> passed | failed | ungraded
            \\-> dial_failed          (REST dial rejected)
    skipped                          (target cannot be QA-called, with reason)
    timed_out                        (no post-prompt within the stale window)

`ungraded` means the call ended and the post-prompt arrived, but it did not
contain the strict JSON verdict. The raw text is kept so a human can read it;
a malformed verdict must never crash the webhook or pass a run by accident.

Bounded like the Pathfinder log so a long-lived process cannot leak memory.
"""
import json
import re
import threading
import time

from experiences.common import MAX_CALL_SECONDS

_MAX_EVENTS_PER_RUN = 100
_RUN_TTL_SECONDS = 6 * 3600
_MAX_RUNS = 500
# A run with no post-prompt this long after it started is reported timed_out.
# The call itself is capped at MAX_CALL_SECONDS by the answer verb; the slack
# covers ring time plus post-prompt generation and webhook delivery.
STALE_AFTER_SECONDS = MAX_CALL_SECONDS + 180

ACTIVE = ("dialing", "connected")
TERMINAL = ("passed", "failed", "ungraded", "dial_failed", "skipped", "timed_out")

_lock = threading.Lock()
_runs: dict[str, dict] = {}


def _prune_locked(now: float) -> None:
    stale = [j for j, r in _runs.items() if now - r["updated_at"] > _RUN_TTL_SECONDS]
    for j in stale:
        del _runs[j]
    if len(_runs) > _MAX_RUNS:
        for j, _r in sorted(_runs.items(), key=lambda kv: kv[1]["updated_at"])[
                :len(_runs) - _MAX_RUNS]:
            del _runs[j]


def _expire_locked(run: dict, now: float) -> None:
    if run["status"] in ACTIVE and now - run["started_at"] > STALE_AFTER_SECONDS:
        run["status"] = "timed_out"
        run["reason"] = run.get("reason") or "no post-prompt verdict arrived"
        run["updated_at"] = now


def start(job_id: str, target: str, scenario_id: str, status: str = "dialing",
          reason: str = "") -> None:
    now = time.time()
    with _lock:
        _prune_locked(now)
        _runs[job_id] = {
            "job_id": job_id, "target": target, "scenario": scenario_id,
            "status": status, "reason": reason, "events": [], "result": None,
            "raw_verdict": None, "call_id": None, "address": None,
            "started_at": now, "updated_at": now,
        }


def update(job_id: str, **fields) -> None:
    with _lock:
        run = _runs.get(job_id)
        if run is None:
            return
        run.update(fields)
        run["updated_at"] = time.time()


def mark_connected(job_id: str) -> None:
    """The QA caller's SWML was fetched: the target answered."""
    with _lock:
        run = _runs.get(job_id)
        if run is not None and run["status"] == "dialing":
            run["status"] = "connected"
            run["updated_at"] = time.time()


def record(job_id: str, kind: str, **fields) -> None:
    """Append one observation from a QA caller tool. Unknown job ids are
    dropped rather than created, exactly as in the Pathfinder log."""
    if not job_id:
        return
    now = time.time()
    with _lock:
        run = _runs.get(job_id)
        if run is None:
            return
        if len(run["events"]) < _MAX_EVENTS_PER_RUN:
            run["events"].append({"kind": kind, "at": round(now - run["started_at"], 2),
                                  **fields})
        run["updated_at"] = now


def finish(job_id: str, status: str, reason: str = "") -> None:
    with _lock:
        run = _runs.get(job_id)
        if run is None:
            return
        run["status"] = status
        if reason:
            run["reason"] = reason
        run["updated_at"] = time.time()


# ── verdict parsing ─────────────────────────────────────────────────────────

_REQUIRED = ("goal_achieved", "issues", "agent_quotes", "asr_suspicions",
             "off_topic_or_unsafe", "summary")


def _candidates(ppd) -> list:
    """Every shape the platform may hand the post-prompt back in: `parsed`
    (it already decoded JSON), then `raw` / `substituted` text."""
    out = []
    if isinstance(ppd, dict):
        parsed = ppd.get("parsed")
        if isinstance(parsed, list):
            out.extend(parsed)
        elif isinstance(parsed, dict):
            out.append(parsed)
        for k in ("raw", "substituted"):
            if isinstance(ppd.get(k), str):
                out.append(ppd[k])
    elif isinstance(ppd, str):
        out.append(ppd)
    return out


def _as_json(candidate):
    if isinstance(candidate, dict):
        return candidate
    if not isinstance(candidate, str):
        return None
    text = candidate.strip()
    # Tolerate a ```json fence; anything looser than that is ungraded.
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    try:
        doc = json.loads(text)
    except (ValueError, TypeError):
        return None
    return doc if isinstance(doc, dict) else None


def parse_verdict(ppd) -> dict | None:
    """The strict verdict, normalized, or None when it is missing/malformed."""
    for cand in _candidates(ppd):
        doc = _as_json(cand)
        if not doc or not all(k in doc for k in _REQUIRED):
            continue
        if not isinstance(doc["goal_achieved"], bool) or not isinstance(
                doc["off_topic_or_unsafe"], bool):
            continue

        def _strs(v):
            return [str(x)[:500] for x in v][:20] if isinstance(v, list) else []

        return {
            "goal_achieved": doc["goal_achieved"],
            "off_topic_or_unsafe": doc["off_topic_or_unsafe"],
            "issues": _strs(doc["issues"]),
            "agent_quotes": _strs(doc["agent_quotes"]),
            "asr_suspicions": _strs(doc["asr_suspicions"]),
            "summary": str(doc["summary"])[:2000],
        }
    return None


def _raw_text(ppd) -> str:
    try:
        text = ppd if isinstance(ppd, str) else json.dumps(ppd)
    except (TypeError, ValueError):
        text = repr(ppd)
    return text[:4000]


def finish_from_postprompt(job_id: str, payload: dict) -> None:
    """Grade a run from the QA caller's post-prompt webhook payload.

    passed  = goal_achieved and not off_topic_or_unsafe
    failed  = a well-formed verdict that says otherwise
    ungraded = the verdict was missing or not the strict JSON shape
    Idempotent: a retried webhook re-grades to the same answer.
    """
    ppd = (payload or {}).get("post_prompt_data")
    verdict = parse_verdict(ppd)
    with _lock:
        run = _runs.get(job_id)
        if run is None:
            return
        if run["status"] in ("skipped", "dial_failed"):
            return
        run["call_id"] = run["call_id"] or (payload or {}).get("call_id")
        if verdict is None:
            run["status"] = "ungraded"
            run["reason"] = "post-prompt was not the strict JSON verdict"
            run["raw_verdict"] = _raw_text(ppd)
        else:
            run["result"] = verdict
            ok = verdict["goal_achieved"] and not verdict["off_topic_or_unsafe"]
            run["status"] = "passed" if ok else "failed"
        run["updated_at"] = time.time()


def get(job_id: str) -> dict | None:
    now = time.time()
    with _lock:
        run = _runs.get(job_id)
        if run is None:
            return None
        _expire_locked(run, now)
        out = {k: v for k, v in run.items() if k != "events"}
        out["events"] = [dict(e) for e in run["events"]]
        out["done"] = run["status"] in TERMINAL
        out["elapsed"] = round(now - run["started_at"], 1)
        return out


def active_count() -> int:
    now = time.time()
    with _lock:
        for run in _runs.values():
            _expire_locked(run, now)
        return sum(1 for r in _runs.values() if r["status"] in ACTIVE)


def reset() -> None:
    """Test hook."""
    with _lock:
        _runs.clear()
