from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from signalwire.rest._base import SignalWireRestError

import db
import sessions as sessions_mod
from experiences import registry
from models import ConnectedSpace
from swx import creds as credsmod
from swx import provision

router = APIRouter(prefix="/api/space")

_STATUS_DESCRIPTIONS = {
    400: "bad request",
    401: "authentication failed",
    403: "not authorized",
    404: "not found",
    409: "conflict",
    422: "unprocessable",
    429: "rate limited",
}


def _sw_error_response(status_code: int) -> JSONResponse:
    """Wrap a SignalWireRestError as a 502, never leaking the raw exception
    text (which could embed the visitor's token via the request URL/body).
    The message is built only from the status code and a short, fixed
    description.
    """
    desc = _STATUS_DESCRIPTIONS.get(status_code, "request failed")
    return JSONResponse(status_code=502,
                        content={"detail": f"SignalWire error: {status_code} {desc}"})


def _generic_error_response() -> JSONResponse:
    """Static 502 for any non-SignalWire provisioning failure (e.g. missing
    app_url). The text is fixed, never built from exception content, so no
    internal detail or credential can leak.
    """
    return JSONResponse(status_code=502,
                        content={"detail": "SignalWire error: provisioning failed"})


class ConnectBody(BaseModel):
    """The three credential fields, plus an optional pasted env block.

    `block` carries whatever the visitor pasted or dropped into the "Paste
    from your Dashboard" textarea: the .ENV block the "API Token Created"
    dialog offers, or the .env file it downloads. It fills in only the fields
    the body left empty, so a field the visitor typed always wins. The block
    is parsed and discarded here; it is never logged, stored, or echoed.
    """
    space: str = ""
    project_id: str = ""
    token: str = ""
    block: str | None = None


@router.post("/connect")
def connect(body: ConnectBody, request: Request):
    space, project_id, token = body.space, body.project_id, body.token
    if body.block:
        parsed = credsmod.parse_env_block(body.block)
        space = space or parsed.get("space", "")
        project_id = project_id or parsed.get("project_id", "")
        token = token or parsed.get("token", "")
    try:
        normalized = credsmod.normalize(space, project_id, token)
        credsmod.validate(normalized)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"detail": str(e)})
    _sid, rec = sessions_mod.current_session(request)
    rec["sw_creds"] = normalized
    s = db.SessionLocal()
    try:
        exists = (s.query(ConnectedSpace)
                    .filter_by(session_id=_sid, project_id=normalized["project_id"]).first())
        if not exists:
            s.add(ConnectedSpace(session_id=_sid,
                                 project_id=normalized["project_id"],
                                 space_name=normalized["space"]))
            s.commit()
    finally:
        s.close()
    return {"connected": True, "space": normalized["space"]}


@router.get("")
def status(request: Request):
    _sid, rec = sessions_mod.current_session(request)
    creds = rec.get("sw_creds")
    return {"connected": bool(creds), "space": creds["space"] if creds else None}


@router.post("/disconnect")
def disconnect(request: Request):
    _sid, rec = sessions_mod.current_session(request)
    rec["sw_creds"] = None
    return {"connected": False}


class AssignBody(BaseModel):
    e164: str


_UNSTABLE_HOST_DETAIL = "Provisioning is disabled on this temporary deployment."


@router.post("/provision/{key}")
def provision_key(key: str, request: Request,
                   creds: dict = Depends(sessions_mod.require_connected_space)):
    if registry.get(key) is None:
        return JSONResponse(status_code=404, content={"detail": f"unknown experience: {key}"})
    settings = request.app.state.settings
    if not settings.stable_public_host:
        return JSONResponse(status_code=409, content={"detail": _UNSTABLE_HOST_DETAIL})
    try:
        result = provision.ensure_handler(creds, key, settings)
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()
    return {"resource_id": result["resource_id"], "address": result["address"],
            "name": provision.handler_name(key)}


@router.get("/numbers")
def numbers(creds: dict = Depends(sessions_mod.require_connected_space)):
    try:
        result = provision.list_numbers(creds)
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()
    return {"numbers": result}


@router.post("/assign/{key}")
def assign(key: str, body: AssignBody, request: Request,
           creds: dict = Depends(sessions_mod.require_connected_space)):
    if registry.get(key) is None:
        return JSONResponse(status_code=404, content={"detail": f"unknown experience: {key}"})
    settings = request.app.state.settings
    if not settings.stable_public_host:
        return JSONResponse(status_code=409, content={"detail": _UNSTABLE_HOST_DETAIL})
    try:
        provision.assign_number(creds, key, body.e164, settings)
    except provision.NumberNotFoundError as e:
        # Visitor-facing message from provision.py; contains the e164 they
        # typed, never any credential.
        return JSONResponse(status_code=400, content={"detail": str(e)})
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()
    return {"assigned": True, "e164": body.e164}


@router.post("/deprovision/{key}")
def deprovision(key: str, request: Request,
                 creds: dict = Depends(sessions_mod.require_connected_space)):
    if registry.get(key) is None:
        return JSONResponse(status_code=404, content={"detail": f"unknown experience: {key}"})
    try:
        removed = provision.remove_handler(creds, key)
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()
    return {"removed": removed, "name": provision.handler_name(key)}
