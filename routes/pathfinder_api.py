"""Pathfinder run driver: the portal's only outbound call path.

Every other demo is a visitor dialing in. Pathfinder navigates a phone tree,
so it has to be the caller, and its target has to be something that answers
with a menu. A run therefore needs two agents on ONE space, bridged on-net:

    POST /api/pathfinder/run
      1. provision showcase-pathfinder_ivr on the run's space (the tree)
      2. provision showcase-pathfinder    on the run's space (navigator),
         with ?job_id= stamped into its SWML URL
      3. store the goal for that job_id on the running navigator instance
      4. REST dial: navigator SWML out, IVR fabric address in

Both legs run on ONE space: the visitor's connected space when they have one,
else the app's house space. Pathfinder is the only outbound path allowed on
house creds, and only because the dial is on-net (Call Fabric address to Call
Fabric address, no PSTN leg, no number), so it cannot reach anyone outside the
space. It must not be gated on a connected space, because every other demo
works with the house creds and this one has to as well. The visitor
watches; there is no browser leg, because a human in the path would be a third
party on a call between two machines.

House runs also count against the per-session quota /api/token uses, and get a
per-tree IVR handler (showcase-pathfinder_ivr-<tree>) so two anonymous
visitors on the shared space can never swap each other's trees.

Rate limiting reuses the token limiter buckets: a run costs the visitor's
space a call, exactly like minting a dial token does, so it belongs under the
same quota rather than a new one a visitor could use to bypass it.
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from signalwire.rest._base import SignalWireRestError

import sessions as sessions_mod
from experiences.pathfinder import runlog
from experiences.pathfinder.trees import DEFAULT_TREE, TREES, get_tree, tree_choices
from ratelimit import client_ip
from ratelimit import limiters
from swx import provision

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/pathfinder")

# This is a RING timeout (SignalWire dials `to` and gives up unanswered after
# this many seconds) -- NOT a call-duration cap. The showcase's actual
# duration cap is MAX_CALL_SECONDS (experiences/common.py, 300s), enforced by
# the answer verb on both legs. 30s is generous for an on-net dial to a same-space fabric
# address that answers immediately.
_RING_TIMEOUT_SECONDS = 30


@router.get("/trees")
def list_trees():
    """The phone trees a visitor can point the navigator at.

    Menu text is deliberately NOT included: the page must not be able to show
    the tree before the navigator has heard it, or the demo would look scripted.
    """
    return {"trees": tree_choices(), "default": DEFAULT_TREE}


@router.post("/run")
def start_run(request: Request, body: dict | None = None,
              creds: dict = Depends(sessions_mod.require_pathfinder_creds)):
    tree_key = str(((body or {}).get("tree") or DEFAULT_TREE)).strip()
    if tree_key not in TREES:
        raise HTTPException(status_code=400, detail="Unknown tree")
    tree = get_tree(tree_key)
    settings = request.app.state.settings
    creds = dict(creds)
    on_house = bool(creds.pop("_house", False))

    # House runs are billed to the operator, so they also sit under the same
    # per-session quota /api/token applies to anonymous calls.
    rec = None
    now = datetime.now(timezone.utc)
    if on_house:
        _sid, rec = sessions_mod.current_session(request)
        window = timedelta(minutes=settings.token_rate_window_minutes)
        rec["token_mints"] = [t for t in rec.get("token_mints", []) if now - t < window]
        if len(rec["token_mints"]) >= settings.token_rate_limit:
            oldest = min(rec["token_mints"])
            retry = max(1, int((oldest + window - now).total_seconds() // 60))
            return JSONResponse(status_code=429, content={
                "detail": f"Run limit reached for now. Try again in about {retry} minutes.",
                "retry_after_minutes": retry})

    lim = limiters(request)
    ip = client_ip(request)
    if not (lim["token_ip"].check(ip) and lim["token_global"].check("*")):
        return JSONResponse(status_code=429, content={
            "detail": "Run limit reached for now. Try again later.",
            "retry_after_minutes": settings.token_rate_window_minutes})

    agent = request.app.state.agents.get("pathfinder")
    if agent is None:
        raise HTTPException(status_code=503, detail="Navigator not available")

    job_id = f"RUN-{uuid.uuid4().hex[:12]}"
    # The goal is stored BEFORE the dial: the navigator's SWML render happens
    # the moment SignalWire fetches it, and a goal that arrives late would
    # navigate with the default instead of the visitor's chosen tree.
    agent.store_goal(job_id, tree["goal"])
    runlog.start(job_id, tree_key, tree["goal"]["goal_label"])

    try:
        if on_house:
            ivr = provision.ensure_handler(creds, "pathfinder_ivr", settings,
                                           query=f"tree={tree_key}",
                                           name_suffix=tree_key)
        else:
            ivr = provision.ensure_handler(creds, "pathfinder_ivr", settings,
                                           query=f"tree={tree_key}")
        navigator_url = provision.authed_url(
            settings, f"/agents/pathfinder?job_id={job_id}")
        call = _dial(creds, navigator_url, ivr["address"])
    except SignalWireRestError as e:
        agent.remove_goal(job_id)
        runlog.finish(job_id, "dial_failed")
        logger.error("pathfinder run failed (SignalWire %s)", e.status_code)
        raise HTTPException(status_code=502,
                            detail="SignalWire rejected the run") from None
    except Exception:
        agent.remove_goal(job_id)
        runlog.finish(job_id, "dial_failed")
        logger.exception("pathfinder run failed")
        raise HTTPException(status_code=502, detail="Could not start the run") from None

    # Only count the run once the dial succeeds, exactly like /api/token
    # only counts a mint once provisioning succeeds -- a rejected run must
    # not burn the visitor's quota.
    lim["token_ip"].hit(ip)
    lim["token_global"].hit("*")
    if rec is not None:
        rec["token_mints"].append(now)

    return {
        "job_id": job_id,
        "tree": tree_key,
        "label": tree["label"],
        "goal": tree["goal"]["goal_label"],
        "target": ivr["address"],
        "call_id": call.get("id") or call.get("call_id"),
        "space": "house" if on_house else "connected",
    }


@router.get("/run/{job_id}")
def run_state(job_id: str, since: int = 0):
    """Breadcrumb poll. Open on purpose: a job_id is an unguessable per-run
    token that carries no visitor data, and the page polling it may outlive the
    session cookie's refresh.
    """
    state = runlog.get(job_id, since)
    if state is None:
        raise HTTPException(status_code=404, detail="Unknown run")
    return state


def _dial(creds: dict, navigator_url: str, target_address: str) -> dict:
    """Place the on-net leg: the navigator's SWML calls the tree's address.

    `to` is the IVR's Call Fabric address on the same space, so the call never
    touches the PSTN and needs no purchased number on either end. `from` is
    required by the API (422 without it) but has no number to carry on an
    on-net leg; the navigator's handler name keeps call logs readable.
    """
    url = f"https://{creds['space']}/api/calling/calls"
    resp = requests.post(
        url,
        json={"command": "dial", "params": {
            "url": navigator_url,
            "from": "/private/showcase-pathfinder",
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
