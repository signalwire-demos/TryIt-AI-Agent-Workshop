"""In-process breadcrumb log for Pathfinder runs.

Every other demo streams its tool activity to the browser with
`swml_user_event`, which the SDK delivers to *connected clients*. A Pathfinder
run has no connected client: both legs are agents, and the visitor is watching
a page that is not on the call. Those events would have no recipient.

They do not need one. The navigator's SWAIG handlers are webhooks served by
this very process, so the decisions are already here as they happen — this
module records them under the run's job_id and the page polls for them. No
platform event feed, no webhook payload to parse, and the log is written from
the same handler return values the tests exercise offline.

Bounded on purpose: a run is a handful of menus, and a portal that keeps every
visitor's run forever would leak memory on a long-lived process.
"""
import threading
import time

_MAX_EVENTS_PER_RUN = 200
_RUN_TTL_SECONDS = 1800
_MAX_RUNS = 200

_lock = threading.Lock()
_runs: dict[str, dict] = {}


def _prune_locked(now: float) -> None:
    stale = [j for j, r in _runs.items() if now - r["updated_at"] > _RUN_TTL_SECONDS]
    for j in stale:
        del _runs[j]
    # Hard ceiling regardless of age: evict least recently touched first.
    if len(_runs) > _MAX_RUNS:
        for j, _r in sorted(_runs.items(), key=lambda kv: kv[1]["updated_at"])[
                :len(_runs) - _MAX_RUNS]:
            del _runs[j]


def start(job_id: str, tree_key: str, goal_label: str) -> None:
    now = time.time()
    with _lock:
        _prune_locked(now)
        _runs[job_id] = {
            "tree": tree_key, "goal": goal_label, "events": [],
            "outcome": "", "started_at": now, "updated_at": now,
        }


def record(job_id: str, kind: str, terminal: bool = False, **fields) -> None:
    """Append one decision. Unknown job ids are dropped rather than created:
    a tool call with no started run is an orphan (expired TTL, restarted
    process), and inventing a run for it would show the page a headless
    breadcrumb with no goal attached.

    `terminal` comes from the handler's returned actions (hangup/transfer),
    not from the event kind: the model can CLAIM human_answered and be
    rejected by the deterministic guard, and a rejected claim must not show
    the page a finished run while the call keeps navigating.
    """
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
        if terminal and kind in ("human_answered", "voicemail_detected", "dead_end"):
            run["outcome"] = kind
        run["updated_at"] = now


def finish(job_id: str, outcome: str = "call_ended") -> None:
    """Close a run whose call ended without any terminal handler firing
    (far-leg hangup, platform timeout). Called from the navigator's
    post-prompt webhook — the one signal that always arrives at the end of a
    call. A run the handlers already finished keeps its real outcome.
    """
    if not job_id:
        return
    with _lock:
        run = _runs.get(job_id)
        if run is not None and not run["outcome"]:
            run["outcome"] = outcome
            run["updated_at"] = time.time()


def get(job_id: str, since: int = 0) -> dict | None:
    with _lock:
        run = _runs.get(job_id)
        if run is None:
            return None
        events = run["events"][max(0, since):]
        return {
            "tree": run["tree"], "goal": run["goal"], "outcome": run["outcome"],
            "events": [dict(e) for e in events],
            "next_index": len(run["events"]),
            "done": bool(run["outcome"]),
        }


def reset() -> None:
    """Test hook: drop all runs so one test's breadcrumbs cannot leak into
    another's assertions."""
    with _lock:
        _runs.clear()
