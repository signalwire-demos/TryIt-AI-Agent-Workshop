"""M5: session-scoped workshop progress, for the SPA gate and overlay.

M8 adds /api/relay/config: the browser SDK contract for the workshop's four
Sigmond orbs (hello/tool/skills/complete), ported from the SDK Workshop's own
`/api/relay/config` (main.py:1044-1081) onto swx.provision's BYO
ensure_workshop_handler/mint_guest_token so the guest token and dial
destination are minted on the visitor's own connected space.
"""
import asyncio
import json
import logging

import requests
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from signalwire.rest._base import SignalWireRestError

import db as dbmod
import sessions
from ratelimit import client_ip, limiters
from models import Call, ConnectedSpace
from routes.space import _generic_error_response, _sw_error_response
from routes.workshop_setup import _normalize_route
from swx import provision
from swx.phone import normalize_phone
from workshop import agent_graph, live_events
from workshop.normalize import normalize_post_prompt

router = APIRouter()

log = logging.getLogger(__name__)

# Logged once per process. This endpoint is polled by every page load, so a
# per-request warning would bury the deploy log rather than flag anything.
_warned_no_lines = False

_LIVE_EVENTS_HEARTBEAT_SECONDS = 0.5
_LIVE_EVENTS_REPLAY_ROWS = 20
_LIVE_EVENT_PUBLIC_FIELDS = ("seq", "ts", "source", "type", "summary", "caption")

_FINAL_SLUG = "complete"
_FINAL_EXPERIENCE = "workshop-complete"
_FINAL_AGENT_ROUTE = "/agents/workshop/complete"
_VIDEO_AGENT_ROUTE = "/agents/workshop/complete-video"
_OUTBOUND_AGENT_ROUTE = "/agents/workshop/complete-outbound"


@router.get("/api/workshop/status")
def workshop_status(request: Request):
    sid, rec = sessions.current_session(request)
    done = False
    s = dbmod.SessionLocal()
    try:
        row = (s.query(ConnectedSpace).filter_by(session_id=sid)
                 .order_by(ConnectedSpace.created_at.desc()).first())
        done = bool(row and row.workshop_done_at)
    finally:
        s.close()
    return {"connected": bool(rec.get("sw_creds")),
            "workshop_done": done,
            "claimed": list(rec.get("claimed", []))}


@router.get("/api/workshop/numbers")
def workshop_numbers(request: Request):
    """Ungated: the dedicated inbound line for each step card, plus whether
    anonymous browser calling (house-space token fallback) is available."""
    import workshop_lines
    global _warned_no_lines
    settings = request.app.state.settings
    # Read the provisioned lines per request rather than caching them onto
    # settings at boot: provisioning is a separate process, so a cached map
    # would leave the cards number-less until someone restarted the app.
    numbers = workshop_lines.effective_numbers(settings)
    # A deployment with house credentials but no lines is always a
    # misconfiguration, never a design: house creds are what make the lines
    # dialable, so having them and no numbers means provisioning was never run
    # HERE. tryit.signalwire.com shipped in exactly this state because the
    # rows were written to a dev workspace's database, and nothing anywhere
    # said so — the cards just rendered empty.
    if not numbers and settings.house_creds is not None and not _warned_no_lines:
        _warned_no_lines = True
        log.warning(
            "no workshop lines on this deployment: house credentials are set "
            "but all three sources came up empty -- WORKSHOP_STEP_NUMBERS, "
            "the workshop_lines table, and the house space itself (no number "
            "on %s is routed to a showcase-workshop-<slug>-line resource). "
            "Every step card renders without click-to-call. Run "
            "scripts/provision_workshop_lines.py, which fixes the space and "
            "the table together. Note that rows provisioned from another "
            "environment are not visible here, but the space is.",
            settings.house_creds["space"])
    return {"numbers": numbers,
            "anonymous_calling": settings.house_creds is not None}


_CALLME_RING_TIMEOUT_SECONDS = 25

# /staging's finale calls the visitor with its own final version. Only that
# one route may be named; anything else gets Complete Sigmond as before.
_STAGING_CALLME_ROUTES = {"staging-complete": "/agents/workshop/staging-complete"}


def _callme_route(body: dict | None) -> str:
    return _STAGING_CALLME_ROUTES.get(str((body or {}).get("route") or ""),
                                      _OUTBOUND_AGENT_ROUTE)


@router.post("/api/workshop/callme")
def workshop_callme(request: Request, body: dict | None = None,
                    creds: dict = Depends(sessions.require_connected_space)):
    """The finale's outbound capstone: Sigmond (the complete agent) dials the
    visitor's own phone. Outbound ALWAYS requires a connected space — the
    call is placed with the visitor's creds and caller ID, never the house's.
    """
    try:
        phone = normalize_phone((body or {}).get("phone") or "")
    except ValueError as e:
        return JSONResponse(status_code=400, content={"detail": str(e)})
    settings = request.app.state.settings

    lim = limiters(request)
    ip = client_ip(request)
    if not (lim["token_ip"].check(ip) and lim["token_global"].check("*")):
        return JSONResponse(status_code=429, content={
            "detail": "Call limit reached for now. Try again later.",
            "retry_after_minutes": settings.token_rate_window_minutes})

    _sid, rec = sessions.current_session(request)
    from_number = (rec.get("setup") or {}).get("phone_number")
    if not from_number:
        try:
            nums = provision.client_for(creds).phone_numbers.list().get("data") or []
        except SignalWireRestError as e:
            return _sw_error_response(e.status_code)
        from_number = nums[0].get("number") if nums else None

    # Buying is the LAST resort, after both the wizard number and anything the
    # space already owns: a repeat visitor must never be charged twice.
    #
    # The capstone is the final thing an attendee does, so "get a number in the
    # workshop first" (what this returned before) ends the session on a dead
    # end they cannot act on. Buying one costs them a local number on their own
    # space, which is the same thing the workshop's setup wizard would have
    # charged them for anyway.
    purchased = None
    if not from_number:
        try:
            available = provision.search_available(creds, area_code=None, limit=1)
        except SignalWireRestError as e:
            return _sw_error_response(e.status_code)
        candidate = (available[0].get("phone_number") if available else None)
        if not candidate:
            return JSONResponse(status_code=400, content={
                "detail": "Your space has no phone number, and no local number "
                          "was available to buy just now. Add a number to your "
                          "Space and try again."})
        try:
            purchased = provision.purchase_number(creds, candidate)["e164"]
        except SignalWireRestError as e:
            return _sw_error_response(e.status_code)
        from_number = purchased
        log.info("callme: bought %s for a space with no number", purchased)

    url = f"https://{creds['space']}/api/calling/calls"
    resp = requests.post(
        url,
        json={"command": "dial", "params": {
            # The outbound variant: audio-only like the PSTN channel, but it
            # waits for the person who answered to speak first and gives them
            # the longer outbound_attention_timeout.
            "url": provision.authed_url(settings, _callme_route(body)),
            "from": from_number,
            "to": phone,
            "timeout": _CALLME_RING_TIMEOUT_SECONDS,
        }},
        auth=(creds["project_id"], creds["token"]),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        timeout=20,
    )
    if resp.status_code >= 400:
        return _sw_error_response(resp.status_code)
    lim["token_ip"].hit(ip)
    lim["token_global"].hit("*")
    # `purchased` is what lets the UI say a number was bought rather than
    # silently spending the visitor's money.
    return {"ok": True, **({"purchased": purchased} if purchased else {})}


@router.get("/api/relay/config")
def relay_config(request: Request, route: str = Query(default=None),
                  creds: dict = Depends(sessions.require_inbound_creds)):
    if route is not None and _normalize_route(route) is None:
        return JSONResponse(status_code=400, content={"detail": f"unknown route: {route}"})
    if route is not None and _normalize_route(route) in getattr(
            request.app.state, "staging_unavailable", ()):
        return JSONResponse(status_code=503,
                            content={"error": "This version is offline right now."})
    settings = request.app.state.settings
    sid, rec = sessions.current_session(request)

    # Anonymous mints ride the house space, so they share the token
    # endpoints' IP/global limits; connected visitors spend their own
    # space's minutes and stay unlimited here, as before.
    if not rec.get("sw_creds"):
        lim = limiters(request)
        ip = client_ip(request)
        if not (lim["token_ip"].check(ip) and lim["token_global"].check("*")):
            return JSONResponse(status_code=429, content={
                "detail": "Call limit reached for now. Try again later.",
                "retry_after_minutes": settings.token_rate_window_minutes})
        lim["token_ip"].hit(ip)
        lim["token_global"].hit("*")
    slug = _normalize_route(route) or "complete"
    # This endpoint mints the token for the IN-BROWSER call, which is the only
    # channel that can carry video. The finale therefore dials Complete
    # Sigmond's video variant: same persona and topics, but with the avatar,
    # vision, and an mp4 recording container instead of the phone channel's
    # audio-only wav (which is what left the avatar black). Steps 1-3 are
    # audio-only versions and keep their own agents.
    if slug == "complete":
        slug = "complete-video"
    elif slug == "staging-complete":
        slug = "staging-complete-video"
    try:
        reg = provision.ensure_workshop_handler(
            creds, slug, settings, sid, shared_space=not rec.get("sw_creds"))
        token = provision.mint_guest_token(creds, reg["address_id"])
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()
    return {"token": token, "destination": reg["address"]}


def _final_agent_graph(request: Request) -> dict:
    """Definition graph for the final Sigmond version; safe empty fallback."""
    agent = request.app.state.workshop_agents.get(_FINAL_SLUG)
    if not agent:
        return {"initial_step": None, "steps": []}
    try:
        return agent_graph.build_graph(agent)
    except Exception:  # noqa: BLE001 -- viewer is best-effort, never 500
        return {"initial_step": None, "steps": []}


def _postprompt_ready(call: dict) -> bool:
    """True only when the normalized record carries real post-prompt content.

    A Call row can exist before the AI summary lands (call-start writes the
    row; the post-prompt webhook fills it in later). The UI grays out the
    "See what Sigmond captured" button until this is true, so the review
    modal never pops open empty.
    """
    if not call:
        return False
    summary = call.get("summary") or {}
    if summary.get("raw") or summary.get("parsed"):
        return True
    if call.get("tools"):
        return True
    state_flow = call.get("state_flow") or {}
    return bool(state_flow.get("steps") or state_flow.get("transitions"))


@router.get("/api/postprompt/final")
def postprompt_final(request: Request):
    """Latest captured post-prompt for THIS session's finale Sigmond call.

    Mirrors the SDK Workshop's own /api/postprompt/final (main.py:701-711),
    session-scoped for the merged multi-attendee backend: one attendee's
    review modal must never surface another attendee's transcript.
    """
    graph = _final_agent_graph(request)
    sid, _rec = sessions.current_session(request)
    s = dbmod.SessionLocal()
    try:
        row = (s.query(Call)
                 .filter_by(session_id=sid, experience=_FINAL_EXPERIENCE)
                 .filter(Call.post_prompt_data.isnot(None))
                 .order_by(Call.id.desc())
                 .first())
        if not row:
            return JSONResponse({"found": False, "ready": False, "call": None, "agent_graph": graph})
        normalized = normalize_post_prompt("Sigmond", _FINAL_AGENT_ROUTE, row.raw_payload or {})
        normalized.pop("raw", None)
        return JSONResponse({"found": True, "ready": _postprompt_ready(normalized),
                             "call": normalized, "agent_graph": graph})
    finally:
        s.close()


def _public_live_event(e: dict) -> dict:
    return {k: e[k] for k in _LIVE_EVENT_PUBLIC_FIELDS}


@router.get("/api/live-events/poll")
def live_events_poll(request: Request, since: int = 0):
    """Polling fallback for the Live Wire feed. Some proxies buffer SSE
    bodies indefinitely (verified live: trycloudflare quick tunnels deliver
    the stream's headers but no body), so the page falls back to this when
    the stream's hello frame never arrives. Same public-field reduction and
    session scoping as the SSE endpoint."""
    sid, _rec = sessions.current_session(request)
    evs = live_events.BUS.since(since, session_id=sid)
    return {"events": [_public_live_event(e) for e in evs],
            "cursor": live_events.BUS.version}


@router.get("/api/live-events")
async def live_events_stream(request: Request):
    """Per-session SSE feed for the Live Wire panel.

    SECURITY: unauthenticated endpoint, so events are reduced to server-built
    summary fields only (_public_live_event) AND scoped to the requesting
    browser's session -- one attendee's call never leaks into another
    session's panel. Anti-buffering headers + heartbeat cadence match the
    sidecar SSE stream (routes/sidecar_api.py:sidecar_stream) since this
    demo hits the same Replit/nginx-class proxy-buffering risk.
    """
    sid, _rec = sessions.current_session(request)

    async def gen():
        # Immediate hello frame: the client uses its arrival to tell a live
        # stream from a proxy that buffers SSE bodies (trycloudflare does);
        # no hello within a few seconds -> it falls back to /poll.
        yield "event: hello\ndata: {}\n\n"
        # Replay a short per-session tail so a freshly-opened panel has
        # context, and advance the cursor past everything already buffered
        # (drain() returns the high-water seq atomically, race-free).
        replay, last = live_events.BUS.drain(0, session_id=sid)
        for e in replay[-_LIVE_EVENTS_REPLAY_ROWS:]:
            yield f"event: live\ndata: {json.dumps([_public_live_event(e)])}\n\n"
        while True:
            if await request.is_disconnected():
                return
            evs, last = live_events.BUS.drain(last, session_id=sid)
            if evs:
                yield f"event: live\ndata: {json.dumps([_public_live_event(e) for e in evs])}\n\n"
            else:
                yield ": keepalive\n\n"
            await asyncio.sleep(_LIVE_EVENTS_HEARTBEAT_SECONDS)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })
