"""Live voice QA: an AI caller phones each demo on-net and grades the call.

Admin only (basic auth on every route) and house space only. A run is:

    POST /admin/api/qa/run {target, scenario?}
      1. validate target: a live, visitor-dialable registry key, never a
         number or address from the request
      2. provision the target's handler on the HOUSE space (plus any peer
         agents it bridges to, same as /api/token does)
      3. store the scenario for a fresh job_id on the qa_caller agent
      4. REST dial, the Pathfinder way: qa_caller SWML (?job_id=) out, the
         target's Call Fabric address in. No PSTN leg, no number.
    GET /admin/api/qa/run/{job_id}
      status + observations; graded once qa_caller's post-prompt lands on
      /webhooks/postprompt (routes/webhooks.py hands QA- job ids to
      experiences/qa_caller/runlog.finish_from_postprompt).

Every scenario is one real on-net call of about one to three minutes, billed
to the house space. That is why there is a concurrency cap (QA_MAX_CONCURRENT,
1 or 2), a global hourly dial cap (QA_MAX_RUNS_PER_HOUR), and only one suite
at a time.
"""
import collections
import logging
import os
import re
import threading
import time
import uuid

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from signalwire.rest._base import SignalWireRestError

from admin.auth import check_admin_auth
from experiences import registry
from experiences.qa_caller import runlog, scenarios
from experiences.qa_caller.agent import JOB_PREFIX
from swx import provision

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/api/qa", dependencies=[Depends(check_admin_auth)])

_RING_TIMEOUT_SECONDS = 30
_FROM_LABEL = "/private/showcase-qa_caller"
_POLL_SECONDS = 3.0

# Targets are registry keys. Anything shaped like a phone number, SIP URI, or
# address is refused before any lookup: QA must never be a way to dial out.
_PSTN_LIKE = re.compile(r"^\s*(tel:|sip:|\+)", re.I)
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_FABRIC_ADDRESS = re.compile(r"^/(public|private)/[A-Za-z0-9_.\-]+(\?[^\s]*)?$")

_cap_lock = threading.Lock()
# Held across "check caps, then start the run" so two starts (an admin click
# and a suite, say) cannot both pass the concurrency check.
_start_lock = threading.Lock()
_dial_times: collections.deque = collections.deque()
_suites: dict[str, dict] = {}
_suite_lock = threading.Lock()


def _max_concurrent() -> int:
    try:
        n = int(os.environ.get("QA_MAX_CONCURRENT", "1"))
    except ValueError:
        n = 1
    return max(1, min(n, 2))


def _max_per_hour() -> int:
    try:
        return max(0, int(os.environ.get("QA_MAX_RUNS_PER_HOUR", "20")))
    except ValueError:
        return 20


def _hourly_used(now: float) -> int:
    while _dial_times and now - _dial_times[0] > 3600:
        _dial_times.popleft()
    return len(_dial_times)


def _cap_block(concurrency: int | None = None) -> str:
    """Why a new dial may not start right now, or '' when it may."""
    with _cap_lock:
        over_hour = _hourly_used(time.time()) >= _max_per_hour()
    if over_hour:
        return "hourly_cap"
    limit = min(concurrency or _max_concurrent(), _max_concurrent())
    if runlog.active_count() >= limit:
        return "concurrency_cap"
    return ""


def reset() -> None:
    """Test hook."""
    with _cap_lock:
        _dial_times.clear()
    with _suite_lock:
        _suites.clear()


def _validate_target(target) -> str:
    target = str(target or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="target is required")
    if (_PSTN_LIKE.match(target) or "/" in target or "@" in target
            or sum(c.isdigit() for c in target) >= 7):
        raise HTTPException(status_code=400, detail=(
            "QA only calls demo agents by registry key on the house space; "
            "phone numbers and addresses are never dialed."))
    if not _KEY_RE.match(target) or registry.get(target) is None:
        raise HTTPException(status_code=400, detail="Unknown target")
    return target


def _house(request: Request) -> dict:
    creds = request.app.state.settings.house_creds
    if not creds:
        raise HTTPException(status_code=503, detail="No house space configured")
    return dict(creds)


def _launch(app, creds: dict, target: str, scenario: dict) -> dict:
    """Provision, store, dial. Returns the run's state; never raises for a
    platform failure (the run is recorded as dial_failed instead)."""
    settings = app.state.settings
    agent = app.state.agents.get("qa_caller")
    job_id = f"{JOB_PREFIX}{uuid.uuid4().hex[:12]}"
    runlog.start(job_id, target, scenario["id"])
    if agent is None:
        runlog.finish(job_id, "dial_failed", "qa_caller agent not available")
        return runlog.get(job_id)
    # Stored BEFORE the dial: the SWML render happens the moment the target
    # answers, and a late scenario would run the default instead.
    agent.store_goal(job_id, scenario)
    try:
        entry = registry.get(target) or {}
        for peer in entry.get("peer_agents", ()):
            # Same as /api/token: a target that bridges to a peer (sidecar ->
            # sidecar_customer) needs the peer's resolved address published.
            provision.handler_registry[peer] = provision.ensure_handler(
                creds, peer, settings)
        reg = provision.ensure_handler(creds, target, settings)
        address = str(reg.get("address") or "")
        if not _FABRIC_ADDRESS.match(address):
            raise ValueError("target did not resolve to a Call Fabric address")
        caller_url = provision.authed_url(
            settings, f"/agents/qa_caller?job_id={job_id}")
        call = _dial(creds, caller_url, address)
    except SignalWireRestError as e:
        agent.remove_goal(job_id)
        runlog.finish(job_id, "dial_failed", f"SignalWire rejected the dial ({e.status_code})")
        logger.error("qa run %s failed (SignalWire %s)", target, e.status_code)
        return runlog.get(job_id)
    except Exception as e:  # noqa: BLE001 -- recorded on the run, never raised
        agent.remove_goal(job_id)
        runlog.finish(job_id, "dial_failed", f"could not start the run: {type(e).__name__}")
        logger.exception("qa run %s failed", target)
        return runlog.get(job_id)
    with _cap_lock:
        _dial_times.append(time.time())
    runlog.update(job_id, address=address,
                  call_id=(call or {}).get("id") or (call or {}).get("call_id"))
    return runlog.get(job_id)


def _dial(creds: dict, caller_url: str, target_address: str) -> dict:
    """On-net leg: qa_caller's SWML calls the target's Call Fabric address.
    Same request shape as routes/pathfinder_api._dial (`from` is required by
    the API even though an on-net leg carries no number)."""
    if not _FABRIC_ADDRESS.match(target_address or ""):
        raise ValueError("refusing to dial a non Call Fabric address")
    url = f"https://{creds['space']}/api/calling/calls"
    resp = requests.post(
        url,
        json={"command": "dial", "params": {
            "url": caller_url,
            "from": _FROM_LABEL,
            "to": target_address,
            "timeout": _RING_TIMEOUT_SECONDS,
        }},
        auth=(creds["project_id"], creds["token"]),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        timeout=20,
    )
    if resp.status_code >= 400:
        raise SignalWireRestError(resp.status_code, resp.text, url, "POST")
    return resp.json() if resp.content else {}


def _skipped(target: str, scenario_id: str, reason: str) -> dict:
    job_id = f"{JOB_PREFIX}{uuid.uuid4().hex[:12]}"
    runlog.start(job_id, target, scenario_id, status="skipped", reason=reason)
    return runlog.get(job_id)


@router.get("/targets")
def list_targets():
    cat = scenarios.catalog()
    return {
        "targets": scenarios.dialable_targets(),
        "scenarios": [{"id": s["id"], "target": s["target"]} for s in cat.get("scenarios", [])],
        "cross_cutting": [{"id": s["id"], "targets": s.get("targets", [])}
                          for s in cat.get("cross_cutting", [])],
        "skipped": cat.get("skipped", {}),
        "caps": {"max_concurrent": _max_concurrent(), "max_per_hour": _max_per_hour()},
    }


@router.post("/run")
def start_run(request: Request, body: dict | None = None):
    body = body or {}
    target = _validate_target(body.get("target"))
    scenario_id = str(body.get("scenario") or "").strip() or None
    reason = scenarios.skip_reason(target)
    if reason:
        return _skipped(target, scenario_id or f"{target}_skipped", reason)
    if target not in scenarios.dialable_targets():
        raise HTTPException(status_code=400, detail="Target is not a dialable demo")
    scenario = scenarios.resolve(target, scenario_id)
    if scenario is None:
        raise HTTPException(status_code=400, detail="Unknown scenario for this target")
    creds = _house(request)
    with _start_lock:
        block = _cap_block()
        if block:
            return JSONResponse(status_code=429,
                                content={"detail": block.replace("_", " ")})
        state = _launch(request.app, creds, target, scenario)
    if state["status"] == "dial_failed":
        return JSONResponse(status_code=502, content=state)
    return state


@router.get("/run/{job_id}")
def run_state(job_id: str):
    state = runlog.get(job_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Unknown run")
    return state


# ── suites ───────────────────────────────────────────────────────────────────

def _spawn(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True, name="qa-suite").start()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _wait_until(pred, timeout: float) -> bool:
    deadline = time.time() + timeout
    while not pred():
        if time.time() > deadline:
            return False
        _sleep(_POLL_SECONDS)
    return True


def _start_when_free(app, creds, item, scenario, concurrency, bound) -> str:
    """Wait for a concurrency slot, then start one suite item. The cap is
    re-checked under _start_lock, so a run started elsewhere while this one
    waited sends it back to waiting instead of past the cap."""
    deadline = time.time() + bound
    while True:
        _wait_until(lambda: runlog.active_count() < concurrency, bound)
        with _start_lock:
            block = _cap_block(concurrency)
            if block == "hourly_cap":
                return _skipped(item["target"], item["scenario"],
                                "hourly cap reached")["job_id"]
            if not block:
                return _launch(app, creds, item["target"], scenario)["job_id"]
        if time.time() > deadline:
            return _skipped(item["target"], item["scenario"],
                            "no concurrency slot freed up")["job_id"]


def _run_suite(app, suite_id: str, creds: dict) -> None:
    suite = _suites[suite_id]
    concurrency = suite["concurrency"]
    bound = runlog.STALE_AFTER_SECONDS + 60
    try:
        for item in suite["items"]:
            if item["skip"]:
                state = _skipped(item["target"], item["scenario"], item["skip"])
                item["job_id"] = state["job_id"]
                continue
            scenario = scenarios.resolve(item["target"], item["scenario"])
            if scenario is None:
                item["job_id"] = _skipped(item["target"], item["scenario"],
                                          "unknown scenario")["job_id"]
                continue
            item["job_id"] = _start_when_free(app, creds, item, scenario,
                                              concurrency, bound)
        _wait_until(lambda: all((runlog.get(i["job_id"]) or {"done": True})["done"]
                                for i in suite["items"] if i.get("job_id")), bound)
        suite["status"] = "done"
    except Exception:  # noqa: BLE001
        logger.exception("qa suite %s crashed", suite_id)
        suite["status"] = "error"
    suite["finished_at"] = time.time()


def _suite_view(suite: dict) -> dict:
    items, counts = [], collections.Counter()
    for item in suite["items"]:
        state = runlog.get(item["job_id"]) if item.get("job_id") else None
        status = state["status"] if state else "pending"
        counts[status] += 1
        items.append({
            "target": item["target"], "scenario": item["scenario"],
            "job_id": item.get("job_id"), "status": status,
            "reason": (state or {}).get("reason") or item.get("skip") or "",
            "result": (state or {}).get("result"),
            "events": (state or {}).get("events", []),
            "raw_verdict": (state or {}).get("raw_verdict"),
            "elapsed": (state or {}).get("elapsed"),
        })
    return {"suite_id": suite["suite_id"], "status": suite["status"],
            "concurrency": suite["concurrency"], "started_at": suite["started_at"],
            "finished_at": suite.get("finished_at"), "counts": dict(counts),
            "items": items}


@router.post("/suite")
def start_suite(request: Request, body: dict | None = None):
    body = body or {}
    targets = body.get("targets")
    if targets is not None:
        if not isinstance(targets, list):
            raise HTTPException(status_code=400, detail="targets must be a list")
        targets = [_validate_target(t) for t in targets]
    try:
        concurrency = int(body.get("concurrency") or _max_concurrent())
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="concurrency must be 1 or 2") from None
    concurrency = max(1, min(concurrency, _max_concurrent()))
    plan = scenarios.suite_plan(targets, bool(body.get("include_cross_cutting", True)))
    if not plan:
        raise HTTPException(status_code=400, detail="No scenarios match")
    creds = _house(request)
    with _suite_lock:
        if any(s["status"] == "running" for s in _suites.values()):
            raise HTTPException(status_code=409, detail="A suite is already running")
        suite_id = f"QS-{uuid.uuid4().hex[:10]}"
        _suites[suite_id] = {"suite_id": suite_id, "status": "running",
                             "concurrency": concurrency, "started_at": time.time(),
                             "items": [dict(p, job_id=None) for p in plan]}
    _spawn(_run_suite, request.app, suite_id, creds)
    return {"suite_id": suite_id, "planned": len(plan), "concurrency": concurrency,
            "max_per_hour": _max_per_hour()}


@router.get("/suite/{suite_id}")
def suite_state(suite_id: str):
    suite = _suites.get(suite_id)
    if suite is None:
        raise HTTPException(status_code=404, detail="Unknown suite")
    return _suite_view(suite)
