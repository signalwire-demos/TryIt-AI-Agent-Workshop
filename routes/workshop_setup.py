"""M7: BYO number wizard — connect the visitor's own space to the workshop
agents (hello/tool/skills/complete) via a self-service phone number.

Ported from the SDK Workshop's /api/setup/* handlers (main.py:1325-1517) and
python/provisioning.py::search_available_with_fallback, minus the workshop's
`_timed` REST-call trace (dropped in v1 -- these endpoints return the same
shapes without a `_trace`/`trace` field).
"""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from signalwire.rest._base import SignalWireRestError

import sessions as sessions_mod
from experiences.workshop_staging import STAGING_AGENTS
from experiences.workshop_steps import WORKSHOP_AGENTS
from swx import provision

router = APIRouter(prefix="/api/setup")

# The staging workshop's versions are selectable on its own page (/staging).
VALID_ROUTES = {slug for slug, _agent_cls in list(WORKSHOP_AGENTS) + list(STAGING_AGENTS)}

_STATUS_DESCRIPTIONS = {
    400: "bad request", 401: "authentication failed", 403: "not authorized",
    404: "not found", 409: "conflict", 422: "unprocessable", 429: "rate limited",
}


def _sw_error_response(status_code: int) -> JSONResponse:
    """Wrap a SignalWireRestError as a 502 built only from the status code
    and a fixed description, so a visitor's token can never leak via the
    raw exception text (matches routes/space.py's error wrapping)."""
    desc = _STATUS_DESCRIPTIONS.get(status_code, "request failed")
    return JSONResponse(status_code=502,
                        content={"detail": f"SignalWire error: {status_code} {desc}"})


def _generic_error_response() -> JSONResponse:
    return JSONResponse(status_code=502,
                        content={"detail": "SignalWire error: provisioning failed"})


def _normalize_route(route) -> str | None:
    """Accept either the bare slug ("hello") or the agent route path
    ("/hello") the workshop page uses as its step identity."""
    slug = str(route).lstrip("/") if route else ""
    return slug if slug in VALID_ROUTES else None


@router.get("/status")
def setup_status(request: Request):
    """Ungated: this reads the visitor's OWN session state and never touches a
    space, so requiring a connected space would be gratuitous and harmful. The
    SDK Workshop answers this anonymously; gating it here would make the
    workshop demand a login before a visitor could dial an agent
    inbound, even though inbound calling itself rides the house space and needs
    no credentials at all.

    An unconnected visitor gets empty setup state, which is the truth.
    """
    _sid, rec = sessions_mod.current_session(request)
    setup = rec.get("setup") or {}
    return {"setup": setup, "route": setup.get("route")}


@router.get("/numbers")
def setup_numbers(creds: dict = Depends(sessions_mod.require_connected_space)):
    try:
        nums = provision.list_numbers(creds)
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()
    return {"numbers": nums[:3]}


class SearchBody(BaseModel):
    area_code: str | None = None


@router.post("/search")
def setup_search(body: SearchBody, creds: dict = Depends(sessions_mod.require_connected_space)):
    if body.area_code and not str(body.area_code).isdigit():
        return JSONResponse(status_code=400, content={"detail": "area_code must be digits"})
    try:
        nums = provision.search_available(creds, body.area_code, 8)
        fell_back = False
        if body.area_code and not nums:
            broadened = provision.search_available(creds, None, 8)
            if broadened:
                nums, fell_back = broadened, True
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()
    return {"numbers": nums, "area_code": body.area_code or None, "fell_back": fell_back}


class SelectBody(BaseModel):
    sid: str | None = None
    phone_number: str | None = None
    route: str | None = None


@router.post("/select")
def setup_select(body: SelectBody, request: Request,
                  creds: dict = Depends(sessions_mod.require_connected_space)):
    route = _normalize_route(body.route)
    if not route:
        return JSONResponse(status_code=400, content={"detail": f"unknown route: {body.route}"})
    if not body.sid and not body.phone_number:
        return JSONResponse(status_code=400,
                            content={"detail": "either sid or phone_number is required"})
    settings = request.app.state.settings
    sid, rec = sessions_mod.current_session(request)
    try:
        if body.sid:
            match = next((n for n in provision.list_numbers(creds) if n["id"] == body.sid), None)
            if not match:
                return JSONResponse(status_code=400,
                                    content={"detail": f"number {body.sid} not found on this space"})
            e164 = match["e164"]
        else:
            bought = provision.purchase_number(creds, body.phone_number)
            e164 = bought["e164"]
        ensured = provision.ensure_workshop_handler(creds, route, settings, sid)
        provision.assign_number_to_resource(provision.client_for(creds), ensured["resource_id"], e164)
    except provision.NumberNotFoundError as e:
        return JSONResponse(status_code=400, content={"detail": str(e)})
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()

    setup = {"phone_number": e164, "route": route, "resource_id": ensured["resource_id"]}
    rec["setup"] = setup
    return {"setup": setup}


class RouteBody(BaseModel):
    route: str | None = None


@router.post("/route")
def setup_route(body: RouteBody, request: Request,
                 creds: dict = Depends(sessions_mod.require_connected_space)):
    route = _normalize_route(body.route)
    if not route:
        return JSONResponse(status_code=400, content={"detail": f"unknown route: {body.route}"})
    sid, rec = sessions_mod.current_session(request)
    setup = rec.get("setup") or {}
    phone_number = setup.get("phone_number")
    if not phone_number:
        return JSONResponse(status_code=400,
                            content={"detail": "no provisioned number; run setup first"})
    settings = request.app.state.settings
    try:
        ensured = provision.ensure_workshop_handler(creds, route, settings, sid)
        provision.assign_number_to_resource(provision.client_for(creds), ensured["resource_id"], phone_number)
    except provision.NumberNotFoundError as e:
        return JSONResponse(status_code=400, content={"detail": str(e)})
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()

    setup = {**setup, "route": route, "resource_id": ensured["resource_id"]}
    rec["setup"] = setup
    return {"setup": setup}


@router.post("/reset")
def setup_reset(request: Request, creds: dict = Depends(sessions_mod.require_connected_space)):
    _sid, rec = sessions_mod.current_session(request)
    rec["setup"] = {}
    return {"ok": True}
