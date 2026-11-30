import json
import logging
import secrets

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.exc import IntegrityError

import db as dbmod
from experiences.pathfinder import runlog as pathfinder_runlog
from experiences.qa_caller import runlog as qa_runlog
from models import Call, ConnectedSpace, utcnow

router = APIRouter()


async def _json_body(request: Request) -> dict:
    try:
        return await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Body must be JSON")


def _check_basic_auth(request: Request):
    import base64
    settings = request.app.state.settings
    if not settings.postprompt_password:
        raise HTTPException(status_code=503, detail="Post-prompt sink not configured")
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        raise HTTPException(status_code=401, detail="Auth required")
    try:
        user, _, pw = base64.b64decode(header.split(" ", 1)[1]).decode().partition(":")
    except Exception:
        raise HTTPException(status_code=401, detail="Bad auth header")
    user_ok = secrets.compare_digest(user, settings.postprompt_user)
    pw_ok = secrets.compare_digest(pw, settings.postprompt_password)
    if not (user_ok & pw_ok):
        raise HTTPException(status_code=401, detail="Bad credentials")


def _extract(payload: dict):
    call_id = payload.get("call_id") or payload.get("call_info", {}).get("call_id")
    ppd = payload.get("post_prompt_data") or {}
    structured = None
    if isinstance(ppd, dict):
        parsed = ppd.get("parsed")
        if isinstance(parsed, list) and parsed:
            structured = parsed[0]
        elif ppd.get("substituted"):
            structured = {"summary": ppd["substituted"]}
        elif ppd.get("raw"):
            structured = {"summary": ppd["raw"]}
        else:
            structured = ppd or None
    summary = None
    if isinstance(structured, dict):
        summary = structured.get("summary") or json.dumps(structured)[:500]
    return call_id, structured, summary


def session_for_project(project_id) -> str | None:
    """ConnectedSpace lookup by project_id -- the last-resort fallback for
    mapping a SignalWire project to the attendee session that connected it.
    project_id has no unique constraint against session_id, so multiple
    ConnectedSpace rows can share it (e.g. reconnects); pick the most
    recently created one rather than assuming exactly one row exists.

    Shared by _session_for_payload's own fallback below and by the Live
    Wire event bus's session resolver (workshop.live_events), which
    correlates debug-event call_info.project_id the same way."""
    if not project_id:
        return None
    s = dbmod.SessionLocal()
    try:
        row = (s.query(ConnectedSpace).filter_by(project_id=str(project_id))
                 .order_by(ConnectedSpace.created_at.desc()).first())
        return row.session_id if row else None
    finally:
        s.close()


def _session_for_payload(payload: dict) -> str | None:
    """Resolve the attendee session a post-prompt belongs to, in order:
    (1) global_data.workshop_session_id / showcase_session_id (workshop
    calls stamp this into SWML global_data), (2) SWMLVars.userVariables.
    showcase_session_id (browser dials stamp this instead), (3) a
    ConnectedSpace lookup by project_id as a last-resort fallback for
    calls whose Call row never got a session_id at call-start."""
    info = payload.get("call_info") or {}
    gd = info.get("global_data") or payload.get("global_data") or {}
    sid = gd.get("workshop_session_id") or gd.get("showcase_session_id")
    if sid:
        return str(sid)
    uv = ((payload.get("SWMLVars") or {}).get("userVariables")) or {}
    if uv.get("showcase_session_id"):
        return str(uv["showcase_session_id"])
    project_id = payload.get("project_id") or info.get("project_id")
    return session_for_project(project_id)


def _apply_postprompt(s, call_id, structured, summary, payload):
    # A Pathfinder run's page polls the run log, not this table. The call can
    # end without any terminal handler firing (far-leg hangup, platform
    # timeout), and the post-prompt is the one signal that always arrives at
    # the end — so it closes any run the handlers never finished.
    gd = ((payload.get("call_info") or {}).get("global_data")
          or payload.get("global_data") or {})
    job_id = str(gd.get("job_id") or "")
    if job_id.startswith("RUN-"):
        pathfinder_runlog.finish(job_id)
    elif job_id.startswith("QA-"):
        # A live QA run is graded by the QA caller's own post-prompt (strict
        # JSON). Grading must never fail the webhook: a malformed verdict is
        # recorded as `ungraded` inside finish_from_postprompt, and anything
        # unexpected beyond that is logged and dropped.
        try:
            qa_runlog.finish_from_postprompt(job_id, payload)
        except Exception:
            logging.getLogger(__name__).exception("QA verdict handling failed")

    call = s.query(Call).filter_by(call_id=call_id).one_or_none()
    if not call:
        call = Call(call_id=call_id, experience="unknown")
        s.add(call)
    call.ended_at = utcnow()
    call.post_prompt_data = structured
    call.summary = summary
    call.raw_payload = payload
    if not call.session_id:
        call.session_id = _session_for_payload(payload)
    s.commit()
    if call.experience == "workshop-complete" and call.session_id:
        # Idempotent: only rows still null get stamped, so a duplicate/
        # retried finale post-prompt never re-flips workshop_done_at to a
        # later timestamp.
        (s.query(ConnectedSpace)
           .filter_by(session_id=call.session_id, workshop_done_at=None)
           .update({"workshop_done_at": utcnow()}, synchronize_session=False))
        s.commit()


@router.post("/webhooks/postprompt")
async def postprompt(request: Request):
    _check_basic_auth(request)
    payload = await _json_body(request)
    call_id, structured, summary = _extract(payload)
    if not call_id:
        raise HTTPException(status_code=400, detail="No call_id in payload")
    s = dbmod.SessionLocal()
    try:
        try:
            _apply_postprompt(s, call_id, structured, summary, payload)
        except IntegrityError:
            # Two webhooks raced the get-or-create on call_id; the loser
            # retries as a plain update against the winner's row.
            s.rollback()
            _apply_postprompt(s, call_id, structured, summary, payload)
    finally:
        s.close()
    return {"ok": True}
