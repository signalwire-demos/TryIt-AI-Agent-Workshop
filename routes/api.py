from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from signalwire.rest._base import SignalWireRestError

import db as dbmod
import sessions as sessions_mod
from models import Call, EngagementEvent
from ratelimit import client_ip, limiters
from routes.space import _generic_error_response, _sw_error_response

router = APIRouter(prefix="/api")


def _derive_observability(payload: dict, duration_seconds):
    """Pure helper: derive an observability summary from a stored post-prompt
    payload (Call.raw_payload). No DB/network access — unit-testable in
    isolation. All fields degrade to empty/None when the payload lacks them.
    """
    payload = payload or {}
    log = payload.get("call_log") or []
    turns, swaig = [], []
    for entry in log:
        if not isinstance(entry, dict):
            continue
        role = entry.get("role")
        entry_tool_calls = entry.get("tool_calls") or []
        for tc in entry_tool_calls:
            if not isinstance(tc, dict):
                continue
            name = (tc.get("function") or {}).get("name")
            if name:
                swaig.append({"name": name})
        if role in ("user", "assistant"):
            content = entry.get("content")
            # A turn is visible in the timeline ONLY when it has spoken text.
            # Content-less tool-call turns are excluded here (they'd render as
            # empty transcript bubbles) but still count toward swaig_count above.
            if isinstance(content, str) and content.strip():
                turns.append({"role": role, "text": content.strip()})
    info = payload.get("call_info") or {}
    recording = (info.get("record_call_url")
                 or payload.get("record_call_url"))
    return {
        "duration_seconds": duration_seconds,
        "turns": turns,
        "turn_count": len(turns),
        "swaig_calls": swaig,
        "swaig_count": len(swaig),
        "recording_url": recording,
    }


@router.get("/nav")
def nav_menu(request: Request):
    """The shared left drawer's demo list — one source of truth for every
    surface (workshop, gallery shell, hosted app pages), replacing the old
    server-rendered overlay partial so static pages can render the identical
    menu. Mirrors the overlay's rules: live/spotlight/external-frame entries
    deep-link into the gallery shell, link-outs go external, a house-only demo
    says so instead of carrying a badge, and a claimed demo carries its
    "in your space" badge.

    The LEARN_GROUP section is lifted to the top and framed by the workshop
    (the landing page) and the SignalWire Recipes link-out, which are menu
    rows rather than registry demos.
    """
    from experiences.registry import LEARN_GROUP, LEARN_LEAD, LEARN_TAIL, rail_groups
    _sid, rec = sessions_mod.current_session(request)
    claimed = set(rec.get("claimed", []))
    groups = []
    for grp in rail_groups():
        items = []
        for e in grp["items"]:
            item = {"key": e["key"], "title": e["title"], "thumb": e.get("thumb", "")}
            if e.get("live") or e.get("spotlight") or e.get("external_frame"):
                item.update(href=f"/experiences#/{e['key']}",
                            claimed=e["key"] in claimed)
                # House-only demos never land in a visitor's own space, so
                # they can never carry an "in your space" badge. Say why
                # inline rather than leaving a connected visitor wondering.
                if e.get("house_only"):
                    item.update(claimed=False, note="runs on our Space")
            else:
                item.update(href=e.get("external_url") or "", external=True)
            items.append(item)
        groups.append({"group": grp["group"], "items": items})
    learn = next((g for g in groups if g["group"] == LEARN_GROUP), None)
    if learn is None:
        learn = {"group": LEARN_GROUP, "items": []}
    else:
        groups.remove(learn)
    learn["items"] = [dict(LEARN_LEAD), *learn["items"], *(dict(i) for i in LEARN_TAIL)]
    return {"groups": [learn, *groups]}


@router.get("/token/{experience}")
def get_token(experience: str, request: Request,
              creds: dict = Depends(sessions_mod.require_inbound_creds)):
    from swx import provision
    from experiences import registry as expreg
    entry = expreg.get(experience)
    from experiences.demo_toggles import is_off
    if (not entry or entry.get("hidden") or not entry.get("live")
            or entry.get("provisionable") is False or is_off(experience)):
        # Hidden agents (like the sidecar's AI buyer) are bridged server-side
        # by SWML connect and are never directly dialable by visitors.
        # provisionable=False means never mintable at all: pathfinder runs two
        # machines on one call, so a visitor leg would be a third party in the
        # middle of it (POST /api/pathfinder/run starts those instead).
        # A demo an admin switched off on the Fleet page answers the same way.
        raise HTTPException(status_code=503, detail="Experience not available yet")
    settings = request.app.state.settings

    # House-only experiences always mint on the app's own space, even for a
    # visitor who has connected theirs. Their SWML bridges to a peer agent at
    # a same-space Call Fabric address, so minting on the visitor's space
    # would hand them a call whose far leg does not exist there.
    if entry.get("house_only"):
        house = settings.house_creds
        if not house:
            raise HTTPException(status_code=503, detail={
                "error": "This demo runs on our SignalWire Space, which isn't "
                         "configured on this deployment."})
        creds = house

    # Rate-limit runs after the 503 gate so an unavailable experience never
    # burns a visitor's quota.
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

    # Only count the mint once it succeeds: an upstream provisioning/guest-token
    # failure must not burn the visitor's quota. Provisioning + minting happen
    # on the VISITOR's own connected space when one is linked; anonymous
    # visitors fall back to the app's house space (inbound is never gated).
    try:
        # Peers first: the experience's SWML connects to them by Call Fabric
        # address, so they must resolve before the visitor is handed a token.
        # Re-running ensure_handler also repoints a peer left over from an
        # earlier deployment at the current URL, which is what keeps the far
        # leg from rotting after a redeploy.
        for peer in entry.get("peer_agents", ()):
            peer_reg = provision.ensure_handler(creds, peer, settings)
            # Hand the RESOLVED Call Fabric address to the agent that will
            # `connect` to it. This is not optional: real addresses carry a
            # generated slug (/public/showcase-sidecar_customer-hygcb), so
            # the agent's name-derived fallback
            # (/public/showcase-sidecar_customer) is a guess. On this space
            # that guess resolves — to an older duplicate still pointed at a
            # long-dead tunnel — so the call would connect to a handler that
            # cannot answer, with nothing logging an error.
            provision.handler_registry[peer] = peer_reg
        # Transfer targets go into the SAME grant as the experience itself.
        # A guest token authorises only the addresses it names, so a concierge
        # token carrying just the concierge address starts the call fine and
        # then cannot move that leg to a demo: transfer_to_demo returns a valid
        # transfer, the platform refuses the address, and the visitor hears
        # "Connecting you to the pizza builder now" followed by nothing.
        #
        # Resolved BEFORE the experience so the experience stays the last
        # ensure_handler call (callers and tests read that as "the one this
        # token is for"), and so the grant still names real slugged addresses
        # rather than name-derived guesses.
        target_ids = [provision.ensure_handler(creds, target, settings)["address_id"]
                      for target in entry.get("transfer_targets", ())]
        reg = provision.ensure_handler(creds, experience, settings)
        # Deduped, own address first. An experience that ends up needing only
        # its own address — no transfer targets, or targets that resolve to the
        # same address — mints exactly as it always did, a single bare id. The
        # wider grant is opt-in, so no demo hands out more reach than it needs.
        grant = list(dict.fromkeys([reg["address_id"], *target_ids]))
        token = provision.mint_guest_token(
            creds, grant if len(grant) > 1 else grant[0])
    except SignalWireRestError as e:
        return _sw_error_response(e.status_code)
    except Exception:
        return _generic_error_response()

    rec["token_mints"].append(now)
    lim["token_ip"].hit(ip)
    lim["token_global"].hit("*")

    # "In your space" badges are about the visitor's OWN space — never mark a
    # claim for a house-space mint. That covers anonymous visitors and, just
    # as importantly, connected visitors dialing a house_only demo: it ran on
    # our space, so nothing was provisioned into theirs to badge.
    if (rec.get("sw_creds") and not entry.get("house_only")
            and experience not in rec["claimed"]):
        rec["claimed"].append(experience)
        s = dbmod.SessionLocal()
        try:
            s.add(EngagementEvent(session_id=sid, event_type="demo_claimed",
                                  experience=experience))
            s.commit()
        finally:
            s.close()

    return {"token": token, "address": reg["address"]}


@router.get("/calls/latest")
def latest_call(request: Request, experience: str = Query(default=None)):
    s = dbmod.SessionLocal()
    try:
        q = s.query(Call).filter_by(session_id=request.state.session_id)
        if experience:
            q = q.filter_by(experience=experience)
        call = q.order_by(Call.id.desc()).first()
        if not call:
            return {}
        duration = None
        if call.started_at and call.ended_at:
            duration = int((call.ended_at - call.started_at).total_seconds())
        return {"call_id": call.call_id,
                "started_at": call.started_at.isoformat() if call.started_at else None,
                "ended_at": call.ended_at.isoformat() if call.ended_at else None,
                "summary": call.summary,
                "post_prompt_data": call.post_prompt_data,
                "observability": _derive_observability(call.raw_payload, duration)}
    finally:
        s.close()


class EventBody(BaseModel):
    event_type: str
    experience: str | None = None
    data: dict | None = None


@router.post("/events")
def post_event(body: EventBody, request: Request):
    import json as _json
    if body.data is not None and len(_json.dumps(body.data)) > 2048:
        raise HTTPException(status_code=413, detail="Event data too large")
    lim = limiters(request)
    ip = client_ip(request)
    if not (lim["events_ip"].check(ip) and lim["events_global"].check("*")):
        raise HTTPException(status_code=429, detail="Too many events")
    lim["events_ip"].hit(ip)
    lim["events_global"].hit("*")
    settings = request.app.state.settings
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.events_retention_days)
    s = dbmod.SessionLocal()
    try:
        # Opportunistic retention: the table has no other pruning path and
        # must not grow without bound on a long-lived deploy.
        s.query(EngagementEvent).filter(EngagementEvent.created_at < cutoff).delete()
        s.add(EngagementEvent(session_id=request.state.session_id,
                              event_type=body.event_type,
                              experience=body.experience, data=body.data))
        s.commit()
    finally:
        s.close()
    return {"ok": True}
