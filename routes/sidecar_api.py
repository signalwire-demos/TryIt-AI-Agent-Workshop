"""Sidecar events pipeline: the `ai_sidecar` verb's `url` webhook lands here
(POST /webhooks/sidecar/events), and the demo panel's browser tab subscribes
to the fan-out (GET /api/sidecar/stream, SSE).

Ported/simplified from signalwire-demos/sidecar's `_on_event` +
`_broadcast_event` (sidecar_app.py:779-921): that version fans out over a
WebSocket to a CDR-backed monitor UI; this one fans out over SSE to the
showcase panel and skips the CDR store entirely (Call-row lifecycle only).
"""
import asyncio
import json
import logging
import os
import time

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

import db as dbmod
from experiences.sidecar import sample_data
from models import Call, utcnow
from routes.webhooks import _check_basic_auth, _json_body

log = logging.getLogger(__name__)

router = APIRouter()

_HEARTBEAT_SECONDS = 15
_QUEUE_MAXSIZE = 64


_ENVELOPE_META_KEYS = {
    "call_info", "channel_data", "call_id", "ts", "timestamp",
    "version", "project_id", "space_id",
}


def _extract_event(payload: dict) -> tuple[str, dict]:
    """Resolve (event_type, event_body) from any of the wire shapes the
    sidecar relay uses. Verified on a live call: events arrive as
    `{"call_info": {...}, "<event_name>": {...}}` envelopes where the event
    NAME is a key, not a `type` field (same envelope family as the debug
    webhook). Older/flat shapes with an explicit `type` are kept working."""
    ev = payload.get("sidecar_event")
    if isinstance(ev, dict):
        return ev.get("type", "unknown"), ev
    if isinstance(payload.get("type"), str):
        return payload["type"], payload
    for key, value in payload.items():
        if key in _ENVELOPE_META_KEYS:
            continue
        if isinstance(value, dict):
            return key, value
        if isinstance(value, str):
            return key, {"content": value}
    return "unknown", payload


def _trim_event(call_id: str | None, evt_type: str, event: dict) -> dict:
    """Reduce a sidecar event to the fields the panel actually renders:
    `{call_id, type, role?, content?, name?, args?, ts}`. Source events carry
    a lot more (tick_id, channel_data, raw provider payloads); none of that
    crosses the wire to the browser."""
    utt = event.get("utterance") if isinstance(event.get("utterance"), dict) else {}
    trimmed = {
        "call_id": call_id,
        "type": evt_type,
        "ts": event.get("ts") or utcnow().isoformat(),
    }
    role = event.get("role") or utt.get("role")
    if role:
        trimmed["role"] = role
    content = (
        event.get("content")
        or event.get("text")
        or event.get("raw")
        or utt.get("content")
        or event.get("response")
        or event.get("customer_text")
    )
    if content is not None:
        trimmed["content"] = content
    name = event.get("name")
    if name:
        trimmed["name"] = name
    args = event.get("arguments") if event.get("arguments") is not None else event.get("args")
    if args is not None:
        trimmed["args"] = args
    return trimmed


def _summary_text(evt_type: str, event: dict) -> str:
    """The end-of-call summary, wherever this frame family happens to put it.

    Production `conversation_summary` frames carry it as `content`; the older
    flat shape put a `summary` key on `final`. Both are read so a wire-shape
    change on either side does not silently drop the text again.
    """
    if evt_type == "conversation_summary":
        raw = event.get("content") or event.get("summary")
    else:
        raw = event.get("summary")
    return str(raw).strip() if raw else ""


def _put_drop_oldest(queue: "asyncio.Queue[str]", payload: str) -> None:
    """Runs on the event loop (scheduled via call_soon_threadsafe). Drops the
    oldest queued frame instead of blocking or raising when a slow
    subscriber's queue is already at capacity."""
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(payload)
    except asyncio.QueueFull:
        pass


def _session_for_call(app, call_id: str | None) -> str | None:
    """Resolve which visitor session owns this call, caching per call_id.
    The Call row is written (with session_id) by the agent mixin at
    SWML-request time, before the first sink event can arrive."""
    if not call_id:
        return None
    cache = getattr(app.state, "sidecar_call_sessions", None)
    if cache is None:
        cache = app.state.sidecar_call_sessions = {}
    if call_id in cache:
        return cache[call_id]
    s = dbmod.SessionLocal()
    try:
        call = s.query(Call).filter_by(call_id=call_id).one_or_none()
    finally:
        s.close()
    session_id = call.session_id if call else None
    if call is not None:  # cache only resolved rows; retry unknown calls later
        # Demo-scale safeguard: this dict grows one entry per call forever
        # otherwise, so drop the whole cache once it gets large.
        if len(cache) > 1000:
            cache.clear()
        cache[call_id] = session_id
    return session_id


def _mark_greeted(app, call_id: str) -> bool:
    """True the first time this call_id is seen, False after.

    A duplicate `start` (relay retry, reconnect) must not re-greet a rep who
    is already three turns into the call. Bounded the same way
    _session_for_call's cache is.
    """
    greeted = getattr(app.state, "sidecar_greeted", None)
    if greeted is None:
        greeted = app.state.sidecar_greeted = set()
    if call_id in greeted:
        return False
    if len(greeted) > 1000:
        greeted.clear()
    greeted.add(call_id)
    return True


def _opener_frame(call_id: str | None) -> dict:
    """The rep's opening line, shaped like any other insight frame so the
    panel renders it through the existing path with no special case.

    WHY synthesize it here rather than prompt for it: `ai_sidecar` only ticks
    on speech, so the coach cannot produce a line before anyone has spoken.
    The rep's hardest moment is the first sentence, and it is the one moment
    the model structurally cannot help with. This fires on `start`, so the
    line is on screen while the buyer's leg is still ringing.
    """
    return {
        "call_id": call_id,
        "type": "insight",
        "content": sample_data.opener(),
        "ts": utcnow().isoformat(),
    }


def _competitor_pass(app, call_id: str, evt_type: str, event: dict, session_id: str | None) -> None:
    """Feed one sidecar event into that call's competitor detector and fan
    out whatever it produces (a new alert, or a position update on one
    already reported).

    `start` creates the per-call detector/sink eagerly (rather than waiting
    for the first utterance) so state exists for the whole call, including
    the window between `start` and the first transcript; `stop`/`final` drop
    it, since a call that has ended cannot produce more mentions and the
    dict must not grow forever across a long-running process.
    """
    from experiences.sidecar import competitors as comp

    if evt_type == "start":
        comp.call_state(app, call_id)
        return
    if evt_type in ("stop", "final"):
        getattr(app.state, "sidecar_detectors", {}).pop(call_id, None)
        return
    if evt_type not in ("utterance", "transcribe.utterance"):
        return

    utt = event.get("utterance") if isinstance(event.get("utterance"), dict) else {}
    text = event.get("content") or event.get("text") or utt.get("content") or ""
    if not text:
        return
    # The wire may hand back a non-string `content` (a dict/number from an
    # odd relay payload); tokenize() only accepts strings, and this whole
    # pass is wrapped by the caller so a bad payload here degrades to "no
    # alert this turn" instead of a 500 that also drops the coaching frame.
    text = str(text)
    leg = str(event.get("role") or utt.get("role") or event.get("direction") or "unknown")
    uid = str(event.get("utterance_id") or event.get("id") or utt.get("id")
              or f"{leg}-{event.get('ts', '')}")
    is_final = bool(event.get("final", event.get("is_final", utt.get("final", True))))
    # Dedupe (AlertSink._recent) and words_to_come both key off this
    # timestamp, and the tool path (agent.py::_flag_competitor) needs to
    # land in the same window to merge into one alert -- so both paths use
    # receipt time rather than the wire's own `ts`, which the two paths
    # cannot be assumed to share a clock with. The wire ts is kept only as
    # informational context on the broadcast frame (see `wire_ts` below).
    wire_ts = event.get("ts")
    ts = time.time()

    st = comp.call_state(app, call_id)
    det, sink = st["detector"], st["sink"]
    for m in det.feed(leg=leg, text=text, ts=ts, utterance_id=uid, is_final=is_final):
        alert, is_new = sink.record(name=m.name, matched=m.matched, leg=m.leg, at=m.at, source="local")
        wtc = det.words_after(leg, uid, m) if is_final else None
        if is_new:
            frame = comp.alert_frame(call_id, alert, wtc)
            if wire_ts is not None:
                frame["wire_ts"] = wire_ts
            broadcast_event(app, frame, session_id)
        if not is_final:
            st["pending"].append((leg, uid, m, alert))
    if is_final and st["pending"]:
        keep = []
        for (pleg, puid, m, alert) in st["pending"]:
            if (pleg, puid) == (leg, uid):
                wtc = det.words_after(leg, uid, m)
                if wtc is not None:
                    broadcast_event(app, comp.position_frame(call_id, alert, wtc), session_id)
            else:
                keep.append((pleg, puid, m, alert))
        st["pending"] = keep


def broadcast_event(app, frame: dict, session_id: str | None = None) -> None:
    """Fan a trimmed sidecar event out over SSE.

    When the frame's call maps to a visitor session, deliver only to that
    session's subscribers. Frames that cannot be attributed (no call_id, or
    a call row without a session) fall back to broadcast so the demo never
    goes dark on an unrecognized wire shape. Live re-verify pending.
    """
    loop = getattr(app.state, "sidecar_loop", None)
    subscribers = getattr(app.state, "sidecar_subscribers", None)
    if not loop or not subscribers:
        return
    payload = json.dumps(frame, default=str)
    for queue, sub_session in list(subscribers.items()):
        if session_id is not None and sub_session != session_id:
            continue
        try:
            loop.call_soon_threadsafe(_put_drop_oldest, queue, payload)
        except RuntimeError:
            # The recorded loop is already closed. Reachable from a SWAIG
            # handler (agent.py::_flag_competitor broadcasts too), which
            # runs on a worker thread and can outlive the SSE loop on
            # shutdown. A frame nobody can receive must never surface as a
            # failed tool call.
            return


def _is_model_insight(evt_type: str, event: dict) -> bool:
    return evt_type == "insight" or (evt_type == "tool_call" and event.get("name") == "insight")


def _fast_pass(app, call_id: str, evt_type: str, event: dict, received_at: float) -> None:
    """One coaching card per buyer turn, plus timing stamps for every
    coach-path event of the turn (experiences/sidecar/fast_coach.py).

    Runs before any database work in the sink so nothing sits between the
    transcript arriving and the card reaching the panel.
    """
    from experiences.sidecar import fast_coach

    if evt_type in ("stop", "final"):
        fast_coach.end_call(app, call_id)
        return
    if evt_type in ("utterance", "transcribe.utterance"):
        utt = event.get("utterance") if isinstance(event.get("utterance"), dict) else {}
        role = event.get("role") or utt.get("role")
        text = event.get("content") or event.get("text") or utt.get("content")
        is_final = bool(event.get("final", event.get("is_final", utt.get("final", True))))
        if not (isinstance(text, str) and text.strip() and is_final):
            return
        if not fast_coach.is_buyer(role):
            fast_coach.rep_spoke(app, call_id)
            return
        opener_shown = call_id in getattr(app.state, "sidecar_greeted", set())
        card = fast_coach.on_buyer_segment(app, call_id, text, received_at, opener_shown)
        if card:
            stage = "turn_refine" if card["replace"] else "turn_line"
            ms = fast_coach.mark(app, call_id, stage, kind=card["kind"], role=role)
            broadcast_event(app, fast_coach.insight_frame(call_id, card, ms),
                            _session_for_call(app, call_id))
        return
    if _is_model_insight(evt_type, event):
        fast_coach.mark(app, call_id, "coach_insight", wire_ts=event.get("ts"))
    elif evt_type == "tool_call":
        fast_coach.mark(app, call_id, "coach_tool_call", name=event.get("name"))
    elif evt_type in ("request", "turn", "tick"):
        fast_coach.mark(app, call_id, f"coach_{evt_type}")


@router.post("/webhooks/sidecar/events")
async def sidecar_events_sink(request: Request):
    _check_basic_auth(request)
    received_at = time.time()
    payload = await _json_body(request)
    if os.getenv("SIDECAR_DEBUG_RAW"):
        try:
            with open(os.getenv("SIDECAR_DEBUG_RAW"), "a") as f:
                f.write(json.dumps({"_received_at": received_at, **payload}, default=str) + "\n")
        except OSError:
            pass
    call_info = payload.get("call_info", {}) or {}
    evt_type, event = _extract_event(payload)
    call_id = (
        call_info.get("call_id")
        or (event.get("channel_data") or {}).get("call_id")
        or event.get("call_id")
        or payload.get("call_id")
    )

    if call_id:
        try:
            _fast_pass(request.app, call_id, evt_type, event, received_at)
        except Exception:
            log.exception("fast coach pass failed for call_id=%s evt_type=%s", call_id, evt_type)

    # Only lifecycle events touch the Call row; skipping the session for the
    # rest keeps per-utterance frames off the database entirely.
    if call_id and evt_type in ("start", "stop", "final", "conversation_summary"):
        s = dbmod.SessionLocal()
        try:
            call = s.query(Call).filter_by(call_id=call_id).one_or_none()
            if evt_type == "start":
                if not call:
                    call = Call(call_id=call_id, experience="sidecar")
                    s.add(call)
            elif evt_type in ("stop", "final", "conversation_summary"):
                if not call:
                    call = Call(call_id=call_id, experience="sidecar")
                    s.add(call)
                # `conversation_summary` lands ~1.5s after `final`, so the row
                # is already closed by the time it
                # arrives. Restamping ended_at here would inflate the call's
                # duration by the summarizer's own latency.
                if evt_type != "conversation_summary":
                    call.ended_at = utcnow()
                summary = _summary_text(evt_type, event)
                if summary:
                    call.summary = summary
                    # Sidecar renders the `ai_sidecar` verb, which has no
                    # post-prompt webhook, so this frame is the only
                    # end-of-call payload the call will ever produce. Without
                    # it the admin console reports a sidecar call as having no
                    # data at all.
                    call.post_prompt_data = {
                        "summary": summary,
                        "source": f"sidecar.{evt_type}",
                    }
            s.commit()
        finally:
            s.close()

    session_id = _session_for_call(request.app, call_id)
    if call_id:
        # Never let a competitor-detection bug take the sink down with it:
        # this runs ahead of the coaching broadcasts below, and a 500 here
        # would 500 the whole webhook, dropping the trimmed utterance frame
        # (and the opener/DB bookkeeping already done above) along with it.
        try:
            _competitor_pass(request.app, call_id, evt_type, event, session_id)
        except Exception:
            log.exception("competitor pass failed for call_id=%s evt_type=%s", call_id, evt_type)
    # Opener before the event that triggered it: the rep should have their
    # line before any transcript arrives. Only on `start`, only once per call.
    if evt_type == "start" and call_id and _mark_greeted(request.app, call_id):
        broadcast_event(request.app, _opener_frame(call_id), session_id)
    frame = _trim_event(call_id, evt_type, event)
    if _is_model_insight(evt_type, event):
        from experiences.sidecar import fast_coach
        if not fast_coach.model_insights_on_hero():
            # The turn card owns the hero (one card per buyer turn). The
            # model's line arrives seconds later and on rep ticks too; it goes
            # out as a note the panel does not draw.
            frame["type"] = "coach_note"
    broadcast_event(request.app, frame, session_id)
    return {"ok": True}


@router.get("/api/sidecar/stream")
async def sidecar_stream(request: Request):
    app = request.app
    if not hasattr(app.state, "sidecar_subscribers"):
        app.state.sidecar_subscribers = {}
    # Captured on first subscribe (matches the plan: "at app startup or
    # first subscribe") -- every subscriber in this single-process demo
    # runs on the same loop, so re-capturing here is a harmless no-op after
    # the first connection.
    app.state.sidecar_loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=_QUEUE_MAXSIZE)
    app.state.sidecar_subscribers[queue] = getattr(request.state, "session_id", None)

    async def gen():
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=_HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield f"data: {payload}\n\n"
        finally:
            app.state.sidecar_subscribers.pop(queue, None)

    # No-cache + anti-buffering headers: proxies (Replit/nginx class) buffer
    # small streamed frames by default, which would defeat the live coach feed.
    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })
