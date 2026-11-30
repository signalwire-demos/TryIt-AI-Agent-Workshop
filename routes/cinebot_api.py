"""Cinebot trailer hold: keep the agent quiet while a trailer plays.

Ported from signalwire-demos/cinebot's /trailer/hold and /trailer/unhold
(ad5914f). get_videos already returns a SWML hold with its result; the browser
refines that hold to the YouTube player's real runtime and releases it when
the viewer closes the trailer.

AUTHORIZATION: the browser sends its own call id, an untrusted value. Only ids
the agent has served a trailer to are accepted (see
experiences.cinebot.agent.remember_trailer_call), and unknown and expired ids
get the same 403 so the endpoint cannot probe which calls are live.

The REST call uses the same creds the browser's token was minted with (its
connected Space, else the house Space), because that is the Space the call is
on.
"""
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

import sessions as sessions_mod
from experiences.cinebot.agent import (TRAILER_HOLD_DEFAULT, TRAILER_HOLD_MAX,
                                       trailer_call_known)
from swx import provision

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/cinebot")


async def _call_id(request: Request):
    try:
        body = await request.json()
    except Exception:
        return None, None, JSONResponse({"error": "invalid JSON body"}, status_code=400)
    body = body if isinstance(body, dict) else {}
    call_id = body.get("call_id")
    if not call_id or not trailer_call_known(call_id):
        return None, body, JSONResponse({"error": "unknown call"}, status_code=403)
    return call_id, body, None


@router.post("/trailer/hold")
async def trailer_hold(request: Request,
                       creds: dict = Depends(sessions_mod.require_inbound_creds)):
    call_id, body, err = await _call_id(request)
    if err:
        return err
    try:
        seconds = int(body.get("seconds"))
    except (TypeError, ValueError):
        seconds = TRAILER_HOLD_DEFAULT
    seconds = max(5, min(TRAILER_HOLD_MAX, seconds))
    try:
        # timeout MUST be a string on the REST command: an int is accepted
        # and then fails asynchronously with calling_error 400 "timeout
        # error", and the agent is never held (cloud-product#21163).
        provision.client_for(creds).calling.ai_hold(call_id, timeout=str(seconds))
    except Exception as e:
        logger.warning("cinebot trailer hold failed for %s: %s", call_id, type(e).__name__)
        return JSONResponse({"error": "hold failed"}, status_code=502)
    return {"held": True, "seconds": seconds}


@router.post("/trailer/unhold")
async def trailer_unhold(request: Request,
                         creds: dict = Depends(sessions_mod.require_inbound_creds)):
    call_id, _body, err = await _call_id(request)
    if err:
        return err
    try:
        provision.client_for(creds).calling.ai_unhold(call_id)
    except Exception as e:
        logger.warning("cinebot trailer unhold failed for %s: %s", call_id, type(e).__name__)
        return JSONResponse({"error": "unhold failed"}, status_code=502)
    return {"held": False}
