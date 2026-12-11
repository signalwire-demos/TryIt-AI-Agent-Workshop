"""Read-side queries for the admin console.

Everything here derives from three tables that already exist -- calls,
engagement_events, connected_spaces -- plus the experience registry. No new
models, no new writes.

Each function takes an open session so a request can reuse one connection
across several panels on the same page.
"""
import json
from datetime import timedelta

from sqlalchemy import func

from models import Call, ConnectedSpace, EngagementEvent, utcnow

# A call open longer than this almost certainly never received its hangup.
GHOST_THRESHOLD_MINUTES = 10


def _aware(dt):
    """SQLite hands back naive datetimes; Postgres hands back aware ones.

    Comparing the two raises, so normalise to UTC-aware before any arithmetic.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        from datetime import timezone
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _elapsed_seconds(started_at, until=None):
    started = _aware(started_at)
    if started is None:
        return 0
    return max(0, int(((until or utcnow()) - started).total_seconds()))


def _fmt_elapsed(seconds):
    minutes, secs = divmod(int(seconds), 60)
    return f"{minutes}:{secs:02d}"


# --------------------------------------------------------------- control room

def live_calls(session, threshold_minutes=GHOST_THRESHOLD_MINUTES):
    """Calls with no ended_at, newest first, each flagged if it looks stuck."""
    rows = (session.query(Call)
            .filter(Call.ended_at.is_(None))
            .order_by(Call.started_at.desc())
            .all())
    now = utcnow()
    out = []
    for row in rows:
        elapsed = _elapsed_seconds(row.started_at, now)
        out.append({
            "call_id": row.call_id,
            "session_id": row.session_id,
            "experience": row.experience,
            "started_at": _aware(row.started_at),
            "elapsed_seconds": elapsed,
            "elapsed": _fmt_elapsed(elapsed),
            "is_ghost": elapsed > threshold_minutes * 60,
        })
    return out


def ghost_calls(session, threshold_minutes=GHOST_THRESHOLD_MINUTES):
    """Live calls open past the threshold: the ones that need hanging up."""
    return [c for c in live_calls(session, threshold_minutes) if c["is_ghost"]]


def close_calls(session, call_ids):
    """Stamp an end on rows that are known to be over. Returns how many.

    `ended_at = started_at`, not `utcnow()`. We know the call is finished; we
    do not know when it finished. Stamping "now" would invent a call that ran
    for however long the row sat open -- 67 hours, in the case that prompted
    this -- and feed that fiction to the median.
    """
    if not call_ids:
        return 0
    rows = (session.query(Call)
            .filter(Call.call_id.in_(list(call_ids)), Call.ended_at.is_(None))
            .all())
    for row in rows:
        row.ended_at = row.started_at
    session.commit()
    return len(rows)


def control_room_stats(session, threshold_minutes=GHOST_THRESHOLD_MINUTES):
    live = live_calls(session, threshold_minutes)
    since = utcnow() - timedelta(hours=24)
    calls_today = (session.query(func.count(Call.id))
                   .filter(Call.started_at >= since).scalar()) or 0

    finished = (session.query(Call)
                .filter(Call.ended_at.isnot(None))
                .order_by(Call.id.desc())
                .limit(200).all())
    # Zero-length rows are bookkeeping, not calls: `close_calls` writes
    # ended_at == started_at for rows the platform disowned. Counting them
    # would drag the median toward zero as ghosts accumulate.
    durations = sorted(
        d for d in (_elapsed_seconds(c.started_at, _aware(c.ended_at))
                    for c in finished) if d > 0)
    median = durations[len(durations) // 2] if durations else 0

    return {
        "live_count": len(live),
        "ghost_count": sum(1 for c in live if c["is_ghost"]),
        "calls_today": calls_today,
        "median_duration": _fmt_elapsed(median),
        "total_calls": (session.query(func.count(Call.id)).scalar()) or 0,
        "total_events": (session.query(func.count(EngagementEvent.id)).scalar()) or 0,
    }


# ------------------------------------------------------------- call inspector

def recent_calls(session, limit=60, search=None):
    query = session.query(Call)
    if search:
        needle = f"%{search.strip().lower()}%"
        query = query.filter(
            func.lower(Call.summary).like(needle)
            | func.lower(Call.experience).like(needle))
    rows = query.order_by(Call.id.desc()).limit(limit).all()

    out = []
    for row in rows:
        ended = _aware(row.ended_at)
        out.append({
            "call_id": row.call_id,
            "session_id": row.session_id,
            "experience": row.experience,
            "started_at": _aware(row.started_at),
            "ended_at": ended,
            "duration": _fmt_elapsed(_elapsed_seconds(row.started_at, ended))
                        if ended else None,
            "summary": row.summary,
            "has_data": bool(row.post_prompt_data),
        })
    return out


def _render_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, indent=2, default=str)
    return str(value)


# Envelope keys worth reading at a glance, in the order an operator asks for
# them: whose space, whose project, then the identifiers needed to find the
# call in the SignalWire dashboard or a log grep. Deliberately excludes
# call_log (the whole transcript) and the content_* keys (always the same).
_ENVELOPE_LABELS = [
    ("project_id", "Project"),
    ("call_id", "Call ID"),
    ("ai_session_id", "AI session"),
    ("app_name", "App"),
    ("conversation_type", "Channel"),
]


def _space_name(session, envelope):
    """Name the space that placed the call.

    The envelope carries a space UUID, which tells an operator nothing.
    connected_spaces already maps project_id to the host the visitor typed
    into the connect modal, so prefer that and keep the UUID as the fallback
    for calls from spaces that never came through the funnel. project_id is
    not unique there (reconnects add rows), so take the most recent.
    """
    project_id = envelope.get("project_id")
    if project_id:
        row = (session.query(ConnectedSpace)
               .filter(ConnectedSpace.project_id == str(project_id))
               .order_by(ConnectedSpace.created_at.desc()).first())
        if row and row.space_name:
            return row.space_name
    return envelope.get("space_id")


def _envelope_meta(session, raw_payload):
    """The post-prompt envelope reduced to a readable strip of pairs."""
    if not isinstance(raw_payload, dict):
        return []
    meta = []
    space = _space_name(session, raw_payload)
    if space:
        meta.append(("Space", str(space)))
    for key, label in _ENVELOPE_LABELS:
        value = raw_payload.get(key)
        if value:
            meta.append((label, str(value)))
    return meta


def call_detail(session, call_id):
    """One call, with post_prompt_data flattened into displayable pairs."""
    row = session.query(Call).filter(Call.call_id == call_id).one_or_none()
    if row is None:
        return None

    fields = []
    data = row.post_prompt_data
    if isinstance(data, dict):
        for key, value in data.items():
            if key == "summary":
                continue  # shown on its own, above the field list
            fields.append((key, _render_value(value)))
    elif data:
        fields.append(("data", _render_value(data)))

    # Three distinct situations the page used to collapse into one sentence.
    # `summary_only` is the common case (a post-prompt that asks for prose
    # arrives as {"summary": ...}), and reporting it as missing data was the
    # bug: the payload is there, it simply has no fields beyond the summary.
    if fields:
        data_state = "fields"
    elif data:
        data_state = "summary_only"
    else:
        data_state = "none"

    ended = _aware(row.ended_at)
    return {
        "call_id": row.call_id,
        "session_id": row.session_id,
        "experience": row.experience,
        "started_at": _aware(row.started_at),
        "ended_at": ended,
        "duration": _fmt_elapsed(_elapsed_seconds(row.started_at, ended))
                    if ended else None,
        "summary": row.summary,
        "fields": fields,
        "data_state": data_state,
        "meta": _envelope_meta(session, row.raw_payload),
        "has_raw_payload": bool(row.raw_payload),
        "raw_payload": json.dumps(row.raw_payload, indent=2, default=str)
                       if row.raw_payload else None,
    }


# --------------------------------------------------------------------- funnel

def funnel_stages(session):
    """The take-it-home path, as counts with drop-off between each step.

    Stage one counts distinct sessions that placed a call rather than rows in
    calls, so one visitor trying four demos is one visitor, not four.
    """
    tried = (session.query(func.count(func.distinct(Call.session_id)))
             .filter(Call.session_id.isnot(None)).scalar()) or 0
    # Calls recorded before a session existed still represent someone trying a
    # demo, so fall back to the row count when no session was ever stamped.
    if tried == 0:
        tried = (session.query(func.count(Call.id)).scalar()) or 0

    connected = (session.query(func.count(ConnectedSpace.id)).scalar()) or 0
    claimed = (session.query(func.count(func.distinct(EngagementEvent.session_id)))
               .filter(EngagementEvent.event_type == "demo_claimed").scalar()) or 0
    finished = (session.query(func.count(ConnectedSpace.id))
                .filter(ConnectedSpace.workshop_done_at.isnot(None)).scalar()) or 0

    raw = [
        ("tried_demo", "Tried a demo", tried),
        ("connected_space", "Connected their own space", connected),
        ("claimed_demo", "Claimed a demo into it", claimed),
        ("finished_workshop", "Finished the workshop", finished),
    ]

    top = raw[0][2]
    stages = []
    previous = None
    for key, label, count in raw:
        drop = None
        if previous is not None and previous > 0:
            drop = round((previous - count) / previous * 100)
        stages.append({
            "key": key,
            "label": label,
            "count": count,
            "pct_of_top": round(count / top * 100) if top else 0,
            "drop_pct": drop,
        })
        previous = count
    return stages


def leaderboards(session, limit=6):
    """Which demos get tried, and which get taken home. Different rankings."""
    tried = (session.query(Call.experience, func.count(Call.id))
             .group_by(Call.experience)
             .order_by(func.count(Call.id).desc())
             .limit(limit).all())
    claimed = (session.query(EngagementEvent.experience,
                             func.count(EngagementEvent.id))
               .filter(EngagementEvent.event_type == "demo_claimed")
               .filter(EngagementEvent.experience.isnot(None))
               .group_by(EngagementEvent.experience)
               .order_by(func.count(EngagementEvent.id).desc())
               .limit(limit).all())
    return {
        "tried": [{"experience": e, "count": c} for e, c in tried],
        "claimed": [{"experience": e, "count": c} for e, c in claimed],
    }


def connected_spaces(session, limit=50):
    rows = (session.query(ConnectedSpace)
            .order_by(ConnectedSpace.created_at.desc())
            .limit(limit).all())
    return [{
        "space_name": r.space_name,
        # Never render the full project id: it is a credential-adjacent
        # identifier for someone else's SignalWire account.
        "project_hint": (r.project_id or "")[:8],
        "created_at": _aware(r.created_at),
        "workshop_done_at": _aware(r.workshop_done_at),
    } for r in rows]


# ---------------------------------------------------------------------- fleet

def fleet_rows(session):
    """One row per registered experience, with its call volume."""
    from experiences.registry import EXPERIENCES

    from experiences.demo_toggles import disabled_keys
    counts = dict(session.query(Call.experience, func.count(Call.id))
                  .group_by(Call.experience).all())
    off = disabled_keys()

    rows = []
    for entry in EXPERIENCES:
        if entry.get("hidden"):
            continue
        key = entry["key"]
        rows.append({
            "key": key,
            "title": entry.get("title") or key,
            "group": entry.get("group") or "",
            "channel": entry.get("channel") or "",
            "live": bool(entry.get("live")),
            "hosted_ui": bool(entry.get("hosted_ui")),
            "tool_count": entry.get("tool_count"),
            "call_count": counts.get(key, 0),
            "enabled": key not in off,
        })
    rows.sort(key=lambda r: (-r["call_count"], r["title"].lower()))
    return rows


# ----------------------------------------------------------------------- tape

def event_tape(session, limit=80, kind=None):
    """One chronological stream across calls, spaces and engagement events.

    Merged in Python rather than SQL: three different tables with three
    different shapes, and the volumes here are small enough that a union query
    would cost more in complexity than it saves.
    """
    items = []

    if kind in (None, "call"):
        for row in (session.query(Call).order_by(Call.id.desc())
                    .limit(limit).all()):
            items.append({
                "kind": "call",
                "at": _aware(row.started_at),
                "title": "Call started",
                "detail": row.experience,
                "session_id": row.session_id,
                "tone": "neutral",
            })

    if kind in (None, "space"):
        for row in (session.query(ConnectedSpace)
                    .order_by(ConnectedSpace.id.desc()).limit(limit).all()):
            items.append({
                "kind": "space",
                "at": _aware(row.created_at),
                "title": "Space connected",
                "detail": row.space_name,
                "session_id": row.session_id,
                "tone": "info",
            })

    if kind in (None, "claim", "event"):
        query = session.query(EngagementEvent)
        if kind == "claim":
            query = query.filter(EngagementEvent.event_type == "demo_claimed")
        for row in query.order_by(EngagementEvent.id.desc()).limit(limit).all():
            is_claim = row.event_type == "demo_claimed"
            if kind in ("claim",) and not is_claim:
                continue
            items.append({
                "kind": "claim" if is_claim else "event",
                "at": _aware(row.created_at),
                "title": "Demo claimed" if is_claim else row.event_type,
                "detail": row.experience or "",
                "session_id": row.session_id,
                "tone": "accent" if is_claim else "muted",
            })

    items.sort(key=lambda e: e["at"] or utcnow(), reverse=True)
    return items[:limit]
