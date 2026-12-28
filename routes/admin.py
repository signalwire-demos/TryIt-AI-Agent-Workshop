"""The admin console: six pages over data the app already records.

Every route is read-only except POST /admin/validator/run, which shells out to
the swaig-test CLI, POST /admin/calls/close-stale, and POST
/admin/fleet/toggle, which switches a demo on or off for visitors. Pages are deliberately server-rendered -- the console is
opened on a laptop mid-event, and a page that works before JavaScript settles
is worth more here than a single-page app.
"""
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import admin.callcheck as callcheck
import admin.queries as queries
import admin.validator as validator
import db as dbmod
from admin.auth import check_admin_auth

router = APIRouter()

# Rendered into every page's nav. Order is the order an operator needs them:
# what is happening now, then what happened, then what it added up to.
NAV = [
    ("/admin", "Control room"),
    ("/admin/calls", "Calls"),
    ("/admin/funnel", "Funnel"),
    ("/admin/fleet", "Fleet"),
    ("/admin/tape", "Tape"),
    ("/admin/validator", "Validator"),
]


def _render(request, template, context):
    ctx = {"nav": NAV, "active": request.url.path}
    ctx.update(context)
    return request.app.state.templates.TemplateResponse(
        request, f"admin/{template}", ctx)


_STATUS_LABELS = {
    "live": "live on platform",
    "ended": "ended on platform",
    "no-record": "no platform record",
    "unknown": "unverified",
}


def _verified_ghosts(request, ghosts):
    """Label each stale row with what SignalWire says about it.

    A ghost is a local inference (no ended_at, opened a while ago). Whether it
    is actually costing anything is a question only the platform can answer,
    so the banner must not assert the answer without asking. Verification is
    strictly additive: if it fails, every row reads "unverified" and the page
    renders exactly as before minus the false claim.
    """
    if not ghosts:
        return [], {}
    settings = request.app.state.settings
    try:
        statuses = callcheck.verify([g["call_id"] for g in ghosts],
                                    settings.house_creds)
    except Exception:
        statuses = {}

    out = []
    for ghost in ghosts:
        status = statuses.get(ghost["call_id"], "unknown")
        out.append({**ghost,
                    "platform_status": status,
                    "platform_label": _STATUS_LABELS.get(status, "unverified")})
    counts = {
        "live": sum(1 for g in out if g["platform_status"] == "live"),
        "checked": sum(1 for g in out if g["platform_status"] != "unknown"),
        "total": len(out),
    }
    return out, counts


# What the platform said that means "this row is not a call any more".
# `unknown` is deliberately absent: failing to reach the API is not evidence
# that a call ended, and treating it as such would hide a genuinely stuck call
# on exactly the day the platform is having trouble.
_DEAD = {"ended", "no-record"}


def _board(request, s):
    """The live board, with rows the platform has disowned removed.

    `live_calls` can only see `ended_at IS NULL`. Reporting all of those as
    "On air" would let the header claim live calls directly above a banner
    saying none of them are live. Only rows already past the ghost
    threshold are verified, so a call in progress is never delayed by a lookup.
    """
    ghosts, ghost_counts = _verified_ghosts(request, queries.ghost_calls(s))
    dead = {g["call_id"] for g in ghosts if g["platform_status"] in _DEAD}
    calls = [c for c in queries.live_calls(s) if c["call_id"] not in dead]
    stats = queries.control_room_stats(s)
    stats["live_count"] = len(calls)
    return calls, ghosts, ghost_counts, stats


@router.get("/admin")
def control_room(request: Request):
    check_admin_auth(request)
    s = dbmod.SessionLocal()
    try:
        calls, ghosts, ghost_counts, stats = _board(request, s)
        return _render(request, "control_room.html", {
            "stats": stats,
            "calls": calls,
            "ghosts": ghosts,
            "ghost_counts": ghost_counts,
            "preflight": _preflight(request),
            "last_validation": validator.last_report(),
        })
    finally:
        s.close()


@router.get("/admin/api/live")
def live_json(request: Request):
    """Polled by the control room so the board refreshes without a reload.

    Filters exactly as the page does. Without that, rows the page dropped
    reappear on the next poll a few seconds later.
    """
    check_admin_auth(request)
    s = dbmod.SessionLocal()
    try:
        calls, _ghosts, _counts, stats = _board(request, s)
        return JSONResponse({
            "stats": stats,
            "calls": [{
                "call_id": c["call_id"],
                "experience": c["experience"],
                "session_id": (c["session_id"] or "")[:8],
                "elapsed": c["elapsed"],
                "is_ghost": c["is_ghost"],
            } for c in calls],
        })
    finally:
        s.close()


@router.post("/admin/calls/close-stale")
def close_stale(request: Request):
    """Close the rows SignalWire confirms are no longer calls.

    The alternative was `sqlite3 showcase.db "UPDATE ..."` over SSH on the
    deploy host, against the only copy of the database, usually mid-event.

    Only rows the platform actively disowned are touched. A row it says is
    still up, or one it could not be asked about, is left exactly as it is:
    the point of asking is to protect the one case that really does cost
    money.
    """
    check_admin_auth(request)
    s = dbmod.SessionLocal()
    try:
        ghosts, _counts = _verified_ghosts(request, queries.ghost_calls(s))
        dead = [g["call_id"] for g in ghosts if g["platform_status"] in _DEAD]
        closed = queries.close_calls(s, dead)
        return JSONResponse({"closed": closed})
    finally:
        s.close()


@router.get("/admin/calls")
def calls_page(request: Request, q: str = "", call_id: str = ""):
    check_admin_auth(request)
    s = dbmod.SessionLocal()
    try:
        rows = queries.recent_calls(s, search=q or None)
        selected = queries.call_detail(s, call_id) if call_id else None
        # Landing on the page with no selection opens the newest call that
        # actually has something to show, rather than an empty right pane.
        if selected is None and not call_id:
            first = next((r for r in rows if r["has_data"] or r["summary"]), None)
            if first:
                selected = queries.call_detail(s, first["call_id"])
        return _render(request, "calls.html", {
            "rows": rows, "selected": selected, "q": q,
            "missing": bool(call_id) and selected is None,
        })
    finally:
        s.close()


@router.get("/admin/funnel")
def funnel_page(request: Request):
    check_admin_auth(request)
    s = dbmod.SessionLocal()
    try:
        return _render(request, "funnel.html", {
            "stages": queries.funnel_stages(s),
            "boards": queries.leaderboards(s),
            "spaces": queries.connected_spaces(s),
        })
    finally:
        s.close()


@router.get("/admin/fleet")
def fleet_page(request: Request):
    check_admin_auth(request)
    s = dbmod.SessionLocal()
    try:
        rows = queries.fleet_rows(s)
        return _render(request, "fleet.html", {
            "rows": rows,
            "busiest": max((r["call_count"] for r in rows), default=0),
            "last_validation": validator.last_report(),
        })
    finally:
        s.close()


@router.post("/admin/fleet/toggle")
async def fleet_toggle(request: Request):
    """Switch one demo on or off (experiences/demo_toggles.py).

    JSON only, and refused from any other origin. The browser re-sends cached
    basic-auth credentials on a cross-site form POST, so without these two
    checks any page an admin visited could flip demos off; a cross-site JSON
    POST needs a CORS preflight this app never grants.
    """
    check_admin_auth(request)
    from urllib.parse import urlsplit
    from experiences import demo_toggles
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.url.netloc:
        return JSONResponse({"error": "cross-origin request refused"}, status_code=403)
    if not request.headers.get("content-type", "").startswith("application/json"):
        return JSONResponse({"error": "send JSON"}, status_code=415)
    try:
        body = await request.json()
        key, enabled = body["key"], body["enabled"]
    except Exception:
        return JSONResponse({"error": "expected {key, enabled}"}, status_code=400)
    if not isinstance(key, str) or not isinstance(enabled, bool):
        return JSONResponse({"error": "expected {key, enabled}"}, status_code=400)
    try:
        await run_in_threadpool(demo_toggles.set_enabled, key, enabled)
    except KeyError:
        return JSONResponse({"error": f"no switchable demo {key!r}"}, status_code=404)
    return JSONResponse({"key": key, "enabled": enabled})


@router.get("/admin/tape")
def tape_page(request: Request, kind: str = ""):
    check_admin_auth(request)
    s = dbmod.SessionLocal()
    try:
        return _render(request, "tape.html", {
            "items": queries.event_tape(s, kind=kind or None),
            "kind": kind,
            "kinds": [("", "All"), ("call", "Calls"), ("space", "Spaces"),
                      ("claim", "Claims"), ("event", "Events")],
        })
    finally:
        s.close()


@router.get("/admin/validator")
def validator_page(request: Request):
    """Shows the last run only. Opening the page must not fork 15 agents."""
    check_admin_auth(request)
    return _render(request, "validator.html", {
        "report": validator.last_report(),
        "targets": validator.agent_targets(),
    })


@router.post("/admin/validator/run")
async def validator_run(request: Request):
    check_admin_auth(request)
    # Each agent is a subprocess that takes seconds; off the event loop it goes.
    report = await run_in_threadpool(validator.run_all)
    return JSONResponse(report)


def _preflight(request):
    """Config and dependency checks that otherwise fail silently at call time.

    Every one of these has bitten before: an unstable host disables
    provisioning, an absent TMDB key degrades cinebot to an error string, and
    a missing scikit-learn drops the guacamole menu matcher to a fuzzy scorer
    that cross-matches categories.
    """
    settings = request.app.state.settings
    checks = [
        ("Provisioning", bool(settings.stable_public_host),
         "Enabled" if settings.stable_public_host else "Disabled: unstable host"),
        ("Post-prompt sink", bool(settings.postprompt_password),
         "Configured" if settings.postprompt_password else "No password set"),
        ("House credentials", bool(settings.house_creds),
         "Present" if settings.house_creds else "Not configured"),
    ]

    try:
        from experiences.guacamole.agent import HAS_SKLEARN
    except Exception:
        HAS_SKLEARN = False
    checks.append(("Menu matcher", HAS_SKLEARN,
                   "TF-IDF active" if HAS_SKLEARN
                   else "scikit-learn missing: fuzzy fallback"))

    import os
    tmdb = bool(os.environ.get("TMDB_API_KEY"))
    checks.append(("TMDB key", tmdb, "Set" if tmdb else "Unset: cinebot degraded"))

    return [{"label": label, "ok": ok, "detail": detail}
            for label, ok, detail in checks]


@router.get("/admin/api/guide-questions")
def guide_questions(request: Request, kind: str | None = None, limit: int = 200):
    """What the staging workshop's guide could not answer, newest first.

    kind=escalated: questions callers left for the SignalWire team, with the
    contact they gave. kind=no_docs_match: searches the docs had nothing for,
    which is the list of what the docs and FAQ are missing.
    """
    check_admin_auth(request)
    from models import GuideQuestion
    s = dbmod.SessionLocal()
    try:
        q = s.query(GuideQuestion)
        if kind:
            q = q.filter(GuideQuestion.kind == kind)
        rows = q.order_by(GuideQuestion.created_at.desc()).limit(max(1, min(limit, 1000))).all()
        return JSONResponse({"questions": [{
            "kind": r.kind, "question": r.question, "name": r.name, "contact": r.contact,
            "agent": r.agent, "call_id": r.call_id,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        } for r in rows]})
    finally:
        s.close()
