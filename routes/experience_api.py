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
    entry = get(key)
    if not entry or entry.get("hidden"):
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
