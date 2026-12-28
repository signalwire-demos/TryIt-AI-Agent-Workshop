from datetime import datetime

from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(prefix="/api/experiences")


@router.get("/guacamole/menu")
def guacamole_menu():
    # Wrapped under "menu" to match the real ported app.js's
    # displayMenu(data.menu) — the same shape the original holyguacamole
    # app.py served (see docs/signalwire-demos/holyguacamole/app.py).
    from experiences.guacamole.agent import MENU
    return {"menu": MENU}


@router.get("/ginos/menu")
def ginos_menu():
    # Wrapped under "menu" to match the real ported app.js's
    # displayMenu(data.menu) — the same shape the original ginospizza
    # app.py served (see docs/signalwire-demos/ginospizza/app.py).
    from experiences.ginos.menu import get_full_menu
    return {"menu": get_full_menu()}


@router.get("/coffee_shop/state")
def coffee_shop_state(call_id: str = Query("", max_length=128)):
    # Upstream coffee-shop's /api/state, same shape (see
    # experiences/coffee_shop/agent.py:state_payload). The order is scoped to
    # the call id asked for and never to "whatever was touched last", so one
    # visitor cannot see another's ticket.
    from experiences.coffee_shop.agent import state_payload
    return state_payload(call_id)


# ── Chess (signalwire-demos/chess /chess/* -> /api/experiences/chess/*) ──────
# The page holds a 128-bit game id it got from /new and sends it with every
# request; that id is the only key to a game, and a call is bound to the game
# its dial named (experiences/chess/state.py). Unknown ids 404, reading never
# creates a game, and anything that can start Stockfish is rate-limited per
# IP and globally. The leaderboard and stats are site-wide by design.

def _chess_budget(request: Request):
    """None, or a 429 when this IP (or everyone) has asked the engine for too
    much this window. Records the hit when allowed."""
    from fastapi.responses import JSONResponse
    from ratelimit import client_ip, limiters
    lim = limiters(request)
    ip = client_ip(request)
    if not (lim["chess_ip"].check(ip) and lim["chess_global"].check("*")):
        return JSONResponse({"error": "Too many chess moves for now. Try again later."},
                            status_code=429)
    lim["chess_ip"].hit(ip)
    lim["chess_global"].hit("*")
    return None


def _chess_unknown():
    from fastapi.responses import JSONResponse
    return JSONResponse({"error": "unknown game_id"}, status_code=404)


def _chess_bad_name():
    from fastapi.responses import JSONResponse
    return JSONResponse({"error": "Names can use letters, numbers, spaces and . ' - _ "
                                  "(up to 32 characters)."}, status_code=400)


@router.post("/chess/new")
def chess_new(request: Request,
              difficulty: str = Query("medium", max_length=16),
              player_color: str = Query("white", max_length=8),
              player_name: str = Query("", max_length=64),
              mode: str = Query("game", max_length=8),
              game_id: str = Query("", max_length=64)):
    """Create a game for the on-screen board (or start over under the id the
    page already holds, so a live call stays bound to it)."""
    from experiences.chess import engine, game, leaderboard, state as store
    name = leaderboard.clean_name(player_name)
    if name is None:
        return _chess_bad_name()
    blocked = _chess_budget(request)
    if blocked:
        return blocked
    if not (game_id and store.reset(game_id, difficulty, player_color, name, mode)):
        game_id = store.create(difficulty, player_color, name, mode)
    with store.locked(game_id) as st:
        if st is None:
            return _chess_unknown()
        message, last = None, None
        try:
            # narrated=False: check_board_moves picks it up once the call starts,
            # so Sigmond announces his opening move.
            _san, last = game.engine_opening(st, source_narrated=False)
        except engine.EngineError:
            message = game.ENGINE_TROUBLE
        body = {"game_id": game_id, "board": game.board_payload(st, game.board_of(st), last)}
    if message:
        body["message"] = message
    return body


@router.post("/chess/move")
def chess_move(request: Request,
               game_id: str = Query(..., max_length=64),
               move: str = Query(..., max_length=32)):
    """Apply a board (click) move; the engine replies. Returns the new board."""
    from experiences.chess import game, nudge, state as store
    if not store.exists(game_id):
        return _chess_unknown()
    blocked = _chess_budget(request)
    if blocked:
        return blocked
    with store.locked(game_id) as st:
        if st is None:
            return _chess_unknown()
        before = len(st["history"])
        ok, message, payload = game.do_player_then_engine(st, move, source="click")
        added = st["history"][before:]
        call_id = st.get("call_id")
    if ok and call_id and added:
        # Same credentials /api/token would mint on for this visitor.
        import sessions as sessions_mod
        rec = sessions_mod.STORE.get(getattr(request.state, "session_id", ""))
        creds = (rec or {}).get("sw_creds") or request.app.state.settings.house_creds
        nudge.push_async(creds, game_id, call_id, added[0],
                         added[1] if len(added) > 1 else None)
    return {"ok": ok, "message": message, "board": payload}


@router.get("/chess/state")
def chess_state(game_id: str = Query(..., max_length=64)):
    """Current board for initial render / resync."""
    from experiences.chess import game, state as store
    with store.locked(game_id) as st:
        if st is None:
            return _chess_unknown()
        return {"board": game.board_payload(st, game.board_of(st))}


@router.get("/chess/analysis")
def chess_analysis(request: Request, game_id: str = Query(..., max_length=64)):
    """Stockfish eval + best move for the current position (Learn-mode eval
    bar and arrow). Cached per position, so re-renders cost nothing."""
    from experiences.chess import engine, state as store
    with store.locked(game_id) as st:
        if st is None:
            return _chess_unknown()
        fen = st["fen"]
        cached = st.get("eval")
        if cached and cached[0] == fen:
            return cached[1]
    blocked = _chess_budget(request)
    if blocked:
        return blocked
    result = engine.position_eval(fen)
    if result is None:
        return {"error": "analysis unavailable"}
    with store.locked(game_id) as st:
        if st is not None and st["fen"] == fen:
            st["eval"] = (fen, result)
    return result


@router.post("/chess/rename")
def chess_rename(game_id: str = Query(..., max_length=64),
                 player_name: str = Query("", max_length=64)):
    """Attach or change the player's name on the current game, so it counts
    on the leaderboard even though the game was created before the name."""
    from experiences.chess import leaderboard, state as store
    name = leaderboard.clean_name(player_name)
    if name is None:
        return _chess_bad_name()
    with store.locked(game_id) as st:
        if st is None:
            return _chess_unknown()
        st["player_name"] = name
        leaderboard.record(st)
    return {"ok": True, "player_name": name}


@router.post("/chess/resign")
def chess_resign(game_id: str = Query(..., max_length=64)):
    """Resign the on-screen game; records the loss for the leaderboard."""
    from experiences.chess import game, state as store
    with store.locked(game_id) as st:
        if st is None:
            return _chess_unknown()
        return {"ok": True, "board": game.resign(st)}


@router.get("/chess/stats")
def chess_stats():
    """Move statistics across all games (voice vs click vs engine, results)."""
    from experiences.chess import leaderboard
    return leaderboard.stats()


@router.get("/chess/leaderboard")
def chess_leaderboard():
    """Per-player standings (difficulty-weighted points) and Sigmond's record."""
    from experiences.chess import leaderboard
    return leaderboard.standings()


@router.get("/chess/gif/{gif_id}")
def chess_gif(gif_id: str):
    """A rendered move animation, rendered on first request and cached."""
    from fastapi.responses import JSONResponse, Response
    from experiences.chess.gifs import get_gif_bytes
    data = get_gif_bytes(gif_id)
    if data is None:
        return JSONResponse({"error": "unknown gif_id"}, status_code=404)
    return Response(content=data, media_type="image/gif",
                    headers={"Cache-Control": "public, max-age=86400"})


def _mask_phone(phone):
    if not phone or len(phone) < 4:
        return "***"
    return f"***-{phone[-4:]}"


def _short_name(name):
    """Abbreviate to first name plus last initial ("Pat Kowalski" -> "Pat K.").
    Single-word names pass through unchanged."""
    parts = (name or "").split()
    if len(parts) < 2:
        return name or ""
    return f"{parts[0]} {parts[-1][0]}."


def _redact_reservation(reservation):
    redacted = {
        key: value for key, value in reservation.items()
        if key != "special_requests"
    }
    redacted["phone"] = _mask_phone(reservation.get("phone"))
    redacted["name"] = _short_name(reservation.get("name"))
    return redacted


@router.get("/bobbys/reservations")
def bobbys_reservations(request: Request):
    # Grouped by date (sorted) with times sorted within each date, matching
    # the real bobbystable app.js's data.reservations[date] shape (see
    # docs/signalwire-demos/bobbystable/app.py). Group on the raw reservation
    # BEFORE redacting so status/date/time filtering sees real values.
    agent = request.app.state.agents["bobbys"]
    grouped = {}
    for res in agent.reservations.values():
        if res.get("status") == "confirmed":
            grouped.setdefault(res["date"], []).append((res.get("time", ""), _redact_reservation(res)))
    out = {}
    for date in sorted(grouped):
        out[date] = [r for _, r in sorted(grouped[date], key=lambda t: t[0])]
    return {"reservations": out, "total_count": sum(len(v) for v in out.values())}


@router.get("/utility/api/stats")
def utility_stats():
    from experiences.utility.mock_utility import get_dashboard_stats
    return get_dashboard_stats()


@router.get("/utility/api/customers")
def utility_customers():
    from experiences.utility.mock_utility import get_all_customers
    result = get_all_customers()
    # PIN gates account access in the pitch; don't expose it on the public
    # dashboard projection. mock_utility itself keeps the pin (other callers,
    # e.g. the agent's PIN-validation tool, still need it).
    result["customers"] = [
        {k: v for k, v in customer.items() if k != "pin"}
        for customer in result.get("customers", [])
    ]
    return result


@router.get("/utility/api/customers/{customer_id}")
def utility_customer_detail(customer_id: int):
    from experiences.utility.mock_utility import get_customer_detail
    return get_customer_detail(customer_id)


@router.get("/utility/api/outages")
def utility_outages():
    from experiences.utility.mock_utility import get_all_outages
    return get_all_outages()


# The outage routes are open to anonymous visitors (the dashboard writes them),
# so everything they store is validated here: the dashboard is shared by every
# visitor, and a stored string is a stored script if it reaches innerHTML.
_OUTAGE_STATUSES = {"active", "scheduled", "resolved"}


def _outage_text(value, field: str, limit: int = 200):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise HTTPException(400, f"{field} must be text of at most {limit} characters")
    return value


def _outage_time(value, field: str):
    if value in (None, ""):
        return None
    try:
        datetime.fromisoformat(str(value))
    except ValueError:
        raise HTTPException(400, f"{field} must be an ISO 8601 time") from None
    return str(value)


def _outage_count(value):
    try:
        count = int(value or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "affected_customers must be a number") from None
    if not 0 <= count <= 10_000_000:
        raise HTTPException(400, "affected_customers is out of range")
    return count


@router.post("/utility/api/outages")
async def utility_create_outage(request: Request):
    from experiences.utility.mock_utility import create_outage
    body = await request.json()
    return create_outage(
        zone=_outage_text(body.get("zone"), "zone"),
        description=_outage_text(body.get("description"), "description", 1000),
        affected_customers=_outage_count(body.get("affected_customers", 0)),
        # Free text: the dashboard asks for things like "2 hours".
        estimated_restoration=_outage_text(body.get("estimated_restoration"),
                                           "estimated_restoration", 100),
    )


@router.put("/utility/api/outages/{outage_id}")
async def utility_update_outage(outage_id: int, request: Request):
    from experiences.utility.mock_utility import update_outage
    body = await request.json()
    status = body.get("status")
    if status is not None and status not in _OUTAGE_STATUSES:
        raise HTTPException(400, "status must be one of: "
                            + ", ".join(sorted(_OUTAGE_STATUSES)))
    return update_outage(
        outage_id,
        status=status,
        # Free text: the dashboard asks for things like "2 hours".
        estimated_restoration=_outage_text(body.get("estimated_restoration"),
                                           "estimated_restoration", 100),
        resolved_at=_outage_time(body.get("resolved_at"), "resolved_at"),
    )


@router.get("/utility/api/payments")
def utility_payments():
    from experiences.utility.mock_utility import get_recent_payments
    return get_recent_payments()


@router.get("/utility/api/phone")
def utility_phone():
    # No PSTN number on the anonymous portal.
    return {"phone_number": None}


@router.get("/utility/api/service-requests")
def utility_service_requests():
    from experiences.utility.mock_utility import get_all_service_requests
    return get_all_service_requests()


@router.get("/cabby/api/bookings")
def cabby_bookings():
    from experiences.cabby import database as cabby_db
    bookings = cabby_db.Database().get_all_bookings()
    # Public dashboard — mask caller PII like every other sibling
    # (bobbys/afterhours): abbreviated name, last-4-only phone.
    for booking in bookings:
        booking["customer_name"] = _short_name(booking.get("customer_name"))
        booking["customer_phone"] = _mask_phone(booking.get("customer_phone"))
    return {"bookings": bookings}


@router.get("/cabby/api/phone")
def cabby_phone():
    # No PSTN number on the anonymous portal — the dashboard's "Call Cabby"
    # card dials over WebRTC via /api/token/cabby instead. The vanity number
    # is display-only marketing copy, not a routable line.
    from experiences.cabby.agent import DISPLAY_PHONE_NUMBER
    return {"phone_number": None, "display": DISPLAY_PHONE_NUMBER}


@router.get("/{key}/config")
def experience_config(key: str, request: Request):
    from experiences.registry import get
    from experiences.demo_toggles import is_off
    entry = get(key)
    if not entry or entry.get("hidden") or is_off(key):
        raise HTTPException(status_code=404, detail="No such experience")
    # Public config; no PSTN number on the anonymous portal, so phone stays None.
    return {"phone_number": None, "company_name": entry["title"]}


def _redact_ticket(ticket):
    """Allowlist only: the public dispatch board gets the ticket id, issue
    type, status, an abbreviated name, and the two non-PII fields the real
    board's display/sort logic needs (is_emergency, created_at). Address,
    unit info, free-text description, ownership, and every callback number
    stay server-side."""
    return {
        "id": ticket.get("id"),
        "issue_type": ticket.get("issue_type"),
        "status": ticket.get("status"),
        "customer_name": _short_name(ticket.get("customer_name")),
        "is_emergency": ticket.get("is_emergency"),
        "created_at": ticket.get("created_at"),
    }


@router.get("/afterhours/requests")
def afterhours_requests(request: Request):
    agent = request.app.state.agents.get("afterhours")
    if agent is None:
        raise HTTPException(status_code=404)
    tickets = list(agent.service_requests.values())
    tickets.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    return {
        "requests": [_redact_ticket(t) for t in tickets],
        "emergency_count": sum(1 for t in tickets if t.get("is_emergency")),
        "total_count": len(tickets),
    }


@router.get("/{key}/tools")
def experience_tools(key: str):
    """Real source for an experience's SWAIG tools, for the Tools drawer.

    Read from the live handlers rather than the registry, which only carries a
    hand-written tools list for two experiences.
    """
    from experiences.registry import get
    from experiences.tool_source import tools_for

    if not get(key):
        raise HTTPException(status_code=404, detail="No such experience")
    return {"key": key, "tools": tools_for(key)}
