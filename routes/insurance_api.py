"""Auto claim intake backend: the chat gateway, handoff to voice and back, and
the live claim state. Everything is same-origin (the session cookie).

G = /api/insurance/chat (the trailing slash is optional):

  POST G                  ChatGateway: start | chat | log | end (Bearer key)
  POST G/escalate         HandoffRouter: end the text leg (origin only)
  POST G/handoff          HandoffRouter: end the call, get the next handle
  POST G/say              HandoffRouter: type into the live call
  POST G/call-token       guest token for the agent's Call Fabric address
  POST G/resume           handle for the next leg when a call never started
  GET  /api/insurance/config  keys, gateway URL, policy, which space runs
  POST /api/insurance/claim   the claim state for a handle's conversation

Which space pays: the session's connected space when it has one, else the
house space. experiences/insurance_claims/hub.py holds one gateway per project.
"""
import asyncio
import hmac
import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from signalwire.ai_chat import GatewayRejection
from signalwire.rest._base import SignalWireRestError
from starlette.routing import Route

import db as dbmod
import sessions as sessions_mod
from experiences.insurance_claims.catalog import POLICY, REGISTRY_KEY
from experiences.insurance_claims.hub import hub
from experiences.insurance_claims.legs import root_of
from models import EngagementEvent
from ratelimit import client_ip, limiters
from routes.space import _generic_error_response, _sw_error_response

router = APIRouter(prefix="/api/insurance")

SUFFIXES = ("/escalate", "/handoff", "/say")
MAX_BODY = 64 * 1024  # the gateway's own request cap; nothing larger is read here


# -- shared helpers --------------------------------------------------------


def _fallback_base(scope_or_request) -> str:
    request = scope_or_request if isinstance(scope_or_request, Request) else Request(scope_or_request)
    return str(request.base_url)


def _public_base(request: Request) -> str:
    return (request.app.state.settings.app_url or str(request.base_url)).rstrip("/")


def _origin_refused(request: Request) -> bool:
    """A foreign Origin header. Same-origin fetches carry the app's own origin."""
    return not hub.origin_ok(request.headers.get("origin"), _fallback_base(request))


def _creds_for(sid: str, settings) -> dict | None:
    """The visitor's connected space, else the house space, else None."""
    rec = sessions_mod.STORE.get(sid or "")
    return (rec or {}).get("sw_creds") or settings.house_creds


def _unavailable(reason: str) -> JSONResponse:
    return JSONResponse({"error": reason}, status_code=503)


NO_SPACE = ("Claim intake runs on this app's own SignalWire Space, which isn't "
            "configured on this deployment.")
NOT_CONFIGURED = "Claim intake isn't configured on this deployment."


# -- gateway + handoff: one ASGI dispatcher per path ----------------------


async def _read_body(receive) -> bytes | None:
    """The whole request body, or None when it is over MAX_BODY."""
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return body
        body += message.get("body", b"")
        if len(body) > MAX_BODY:
            return None
        if not message.get("more_body"):
            return body


def _replay(body: bytes, receive):
    """A `receive` that hands the already-read body to the downstream app once."""
    sent = False

    async def replay():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


def _over_limit(request: Request, body: dict) -> bool:
    """Per-IP and process-wide caps on new conversations and on turns.

    Counted only when the request is going to be forwarded, and checked
    together first, so a refused request records nothing.
    """
    limits = hub.limits
    ip = client_ip(request)
    method = body.get("method", "chat")
    new = method == "start" or (method == "chat" and not body.get("handle"))
    turn = method == "chat"
    if new and not (limits["new_ip"].check(ip) and limits["new_global"].check("*")):
        return True
    if turn and not limits["turns_ip"].check(ip):
        return True
    if new:
        limits["new_ip"].hit(ip)
        limits["new_global"].hit("*")
    if turn:
        limits["turns_ip"].hit(ip)
    return False


class GatewayDispatch:
    """Forwards a request to the SDK's routers for the right project.

    The gateway streams its response (keepalive padding on slow turns), so the
    request is forwarded as ASGI rather than buffered into a Response.
    """

    def __init__(self, suffix: str):
        self.suffix = suffix  # the path inside the SDK sub-app

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        base = _fallback_base(request)

        if _origin_refused(request):
            return await JSONResponse({"error": "origin not allowed"}, status_code=403)(scope, receive, send)
        if not hub.available():
            return await _unavailable(NOT_CONFIGURED)(scope, receive, send)
        creds = _creds_for(getattr(request.state, "session_id", ""), hub.settings)
        if not creds:
            return await _unavailable(NO_SPACE)(scope, receive, send)
        if self.suffix == "/":
            # Read the (small) body to decide, then replay it downstream; the
            # gateway's streamed response is never buffered.
            raw = await _read_body(receive)
            if raw is None:
                return await JSONResponse({"error": "request too large"}, status_code=413)(scope, receive, send)
            receive = _replay(raw, receive)
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and _over_limit(request, parsed):
                return await JSONResponse({"error": "busy"}, status_code=429)(scope, receive, send)
        try:
            entry = hub.entry(creds, base)
        except RuntimeError:
            return await _unavailable(NOT_CONFIGURED)(scope, receive, send)

        inner = dict(scope, path=self.suffix, raw_path=self.suffix.encode(), root_path="")
        await entry.app(inner, receive, send)


def mount_gateways(app) -> None:
    """Register the gateway and handoff paths. Called before the app's catch-alls."""
    for path, suffix in (("/api/insurance/chat", "/"), ("/api/insurance/chat/", "/"),
                         *((f"/api/insurance/chat{s}", s) for s in SUFFIXES)):
        app.router.routes.append(Route(path, GatewayDispatch(suffix)))


# -- this app's voice routes ----------------------------------------------


async def _guarded(request: Request):
    """Same rules as the gateway: the app's own origin, the key, a valid
    handle. Returns (creds, entry, conversation_id) or a JSONResponse."""
    base = _fallback_base(request)

    def refuse(status: int, reason: str):
        return JSONResponse({"error": reason}, status_code=status)

    if not hub.available():
        return _unavailable(NOT_CONFIGURED)
    if _origin_refused(request):
        return refuse(403, "origin not allowed")
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer ") or not hmac.compare_digest(
            auth[7:].strip(), hub.key()):
        return refuse(401, "bad key")
    try:
        body = await request.json()
    except Exception:
        return refuse(400, "bad request")
    if not isinstance(body, dict):
        return refuse(400, "bad request")
    creds = _creds_for(request.state.session_id, hub.settings)
    if not creds:
        return _unavailable(NO_SPACE)
    try:
        entry = hub.entry(creds, base)
    except RuntimeError:
        return _unavailable(NOT_CONFIGURED)
    try:
        conversation_id = entry.gateway.read_handle(body.get("handle") or "")
    except GatewayRejection as rej:
        return refuse(rej.status, rej.reason)
    return creds, entry, conversation_id


@router.post("/chat/call-token")
async def call_token(request: Request):
    """A guest token that can dial only the claims agent's Call Fabric address.

    Spend guard and claim bookkeeping match routes/api.py:get_token: the
    per-session window, the IP and process windows, nothing counted until the
    mint succeeds, and a mint on a connected visitor's own space is the one
    that records demo_claimed.
    """
    guarded = await _guarded(request)
    if isinstance(guarded, JSONResponse):
        return guarded
    creds, _entry, _cid = guarded
    settings = request.app.state.settings

    sid, rec = sessions_mod.current_session(request)
    window = timedelta(minutes=settings.token_rate_window_minutes)
    now = datetime.now(timezone.utc)
    rec["token_mints"] = [t for t in rec["token_mints"] if now - t < window]
    if len(rec["token_mints"]) >= settings.token_rate_limit:
        oldest = min(rec["token_mints"])
        retry = max(1, int((oldest + window - now).total_seconds() // 60))
        return JSONResponse(status_code=429, content={
            "detail": "Call limit reached for now. "
                      f"Try again in about {retry} minutes.",
            "retry_after_minutes": retry})
    lim = limiters(request)
    ip = client_ip(request)
    if not (lim["token_ip"].check(ip) and lim["token_global"].check("*")):
        return JSONResponse(status_code=429, content={
            "detail": "Call limit reached for now. Try again later.",
            "retry_after_minutes": settings.token_rate_window_minutes})

    from swx import provision
    registry_key = REGISTRY_KEY

    def mint():
        reg = provision.ensure_handler(creds, registry_key, settings)
        return reg, provision.mint_guest_token(creds, reg["address_id"])

    try:
        reg, token = await asyncio.to_thread(mint)
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()

    rec["token_mints"].append(now)
    lim["token_ip"].hit(ip)
    lim["token_global"].hit("*")

    # Only a mint on the visitor's OWN connected space is a claim.
    if rec.get("sw_creds") and registry_key not in rec["claimed"]:
        rec["claimed"].append(registry_key)
        s = dbmod.SessionLocal()
        try:
            s.add(EngagementEvent(session_id=sid, event_type="demo_claimed",
                                  experience=registry_key))
            s.commit()
        finally:
            s.close()

    return JSONResponse({"token": token, "address": reg["address"]})


@router.post("/chat/resume")
async def resume(request: Request):
    """A handle for the next text leg, when a call never got going."""
    guarded = await _guarded(request)
    if isinstance(guarded, JSONResponse):
        return guarded
    _creds, entry, conversation_id = guarded
    handle = entry.gateway.mint_handle(entry.handoff.next_conversation_id(conversation_id))
    return JSONResponse({"handle": handle})


# -- claim state and config -------------------------------------------------


@router.post("/claim")
async def claim_state(request: Request):
    """The claim for the handle's conversation, for the page to render."""
    guarded = await _guarded(request)
    if isinstance(guarded, JSONResponse):
        return guarded
    _creds, _entry, conversation_id = guarded
    return JSONResponse(hub.claims.state(root_of(conversation_id)), headers={"Cache-Control": "no-store"})


@router.post("/answer")
async def record_answer(request: Request):
    """Record an answer the visitor tapped on an answer card.

    Taps go through the same validator and rules as Riley's tool, but in code,
    before the message reaches the model: the claim card and the safety pause
    never depend on the model choosing to call record_claim_detail.
    """
    guarded = await _guarded(request)
    if isinstance(guarded, JSONResponse):
        return guarded
    _creds, _entry, conversation_id = guarded
    body = await request.json()
    field, value = body.get("field"), body.get("value")
    if not isinstance(field, str) or not isinstance(value, str) or not value.strip() or len(value) > 600:
        return JSONResponse({"error": "bad request"}, status_code=400)
    root = root_of(conversation_id)
    result = hub.claims.record(root, field, value)
    return JSONResponse({"ok": result.ok, "state": hub.claims.state(root)},
                        headers={"Cache-Control": "no-store"})


@router.get("/config")
def insurance_config(request: Request):
    """Same-origin and session-aware: the key, the gateway URL, the demo
    policyholder, and whether it is running on the visitor's own space."""
    if not hub.available():
        return _unavailable(NOT_CONFIGURED)
    _sid, rec = sessions_mod.current_session(request)
    creds = rec.get("sw_creds")
    return JSONResponse({
        "key": hub.key(),
        "gateway": f"{_public_base(request)}/api/insurance/chat",
        "policy": POLICY,
        "space": {"connected": bool(creds), "name": creds["space"] if creds else None},
    }, headers={"Cache-Control": "no-store"})
