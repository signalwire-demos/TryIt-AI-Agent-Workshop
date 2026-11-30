"""One coaching line per buyer turn, on screen within a second.

The coach's own path to the screen is long: the sidecar waits out its idle
timer, the model picks a tool, our SWAIG handler answers, the model writes the
insight, and the platform posts it to the events sink. That is seconds after
the buyer stops talking, and the model emits on every tick (the rep's speech
included), so one buyer turn used to paint several cards. This module owns
the hero instead:

- A buyer TURN opens on the buyer's first final utterance after the rep last
  spoke (or after a long gap, in case the rep's leg is mislabelled), and
  closes when the rep speaks. Each turn gets exactly one card (`turn_id`).
- The card is picked by intent, read from the buyer's LAST question first,
  because that is what the rep has to answer. Lines come from
  sample_data.COACH_LINES, which quotes the same facts the buyer's prompt
  does, and every line answers the buyer rather than deflecting.
- While the buyer is still talking (more final segments in the same turn) the
  card may be sharpened IN PLACE, same `turn_id`, when a later segment
  carries a more specific intent. The panel replaces the hero text; it never
  adds a second card for the turn.
- The model's own insights are kept off the hero (see `model_insights_on_hero`);
  its tools still drive the context cards and competitor alerts.

Timing: every coach-path event for a turn is stamped relative to the buyer's
final utterance (receipt time on this server), logged as one line per stage,
and appended to SIDECAR_TIMING_LOG as JSONL when that env var is set.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

from experiences.sidecar import sample_data

log = logging.getLogger(__name__)

# Mirrors laneFor() in web/sidecar/app.js: the AI buyer is dialed out by the
# `connect` verb as the sidecar's "local-caller" leg. Roles the panel treats
# as the rep are the rep; anything else (including unknown) counts as the
# buyer, the same guess the panel makes.
_REP_ROLES = {"remote-caller", "agent", "rep", "user"}

# A buyer segment this long after the previous one starts a new turn even if
# no rep utterance was seen, so a mislabelled rep leg cannot freeze the card.
_NEW_TURN_GAP_S = 8.0

# At most this many in-place refinements per turn, so the card settles.
_MAX_REFINES = 2

# Intent keywords, highest priority first. Whole-word matches only.
_INTENTS: list[tuple[str, tuple[str, ...]]] = [
    ("support", ("support", "ticket", "tickets", "response time", "response times",
                 "unresolved", "outage", "dropped calls")),
    ("contract", ("contract", "commitment", "commit", "locked", "lock in", "term",
                  "terms", "multi-year", "flexibility", "flexible", "cancel")),
    ("value", ("feature", "features", "benefit", "benefits", "justify", "worth",
               "value", "advantage", "advantages", "unique", "sets you apart",
               "different", "difference")),
    ("switching", ("switch", "switching", "migrate", "migration", "risk", "transition",
                   "cutover", "porting")),
    ("price", ("price", "pricing", "cost", "costs", "cheaper", "expensive", "quote",
               "quoted", "spend", "discount", "match", "beat", "compete", "lower")),
    ("closing", ("next step", "next steps", "timeline", "sign", "decide", "decision",
                 "approve", "approval", "who else", "budget")),
    ("positive", ("makes sense", "sounds good", "fair enough", "good point",
                  "that helps", "i like", "interesting")),
]
_RANK = {kind: i for i, (kind, _) in enumerate(_INTENTS)}
_RANK["fallback"] = _RANK["opening"] = len(_INTENTS)


def model_insights_on_hero() -> bool:
    """SIDECAR_MODEL_INSIGHTS=1 puts the model's own insights back on the
    hero alongside the turn lines (the pre-turn-gating behaviour)."""
    return os.getenv("SIDECAR_MODEL_INSIGHTS", "").strip() in ("1", "true", "yes")


def _calls(app) -> dict:
    calls = getattr(app.state, "sidecar_fast", None)
    if calls is None:
        calls = app.state.sidecar_fast = {}
    return calls


def _state(app, call_id: str) -> dict:
    calls = _calls(app)
    st = calls.get(call_id)
    if st is None:
        if len(calls) > 1000:
            calls.clear()
        st = calls[call_id] = {
            "next": {},          # intent -> index of the next unused line
            "turn": 0,           # current turn number (turn_id suffix)
            "open": False,       # buyer turn in progress, rep has not replied
            "kind": None,        # intent of the card on screen for this turn
            "line": None,        # the card's text
            "refines": 0,
            "last_buyer_at": 0.0,
            "turn_at": None,     # timing origin for the turn
            "seen": set(),       # timing stages already logged this turn
        }
    return st


def end_call(app, call_id: str) -> None:
    _calls(app).pop(call_id, None)


def is_buyer(role: str | None) -> bool:
    return (role or "").strip().lower() not in _REP_ROLES


def _has(lowered: str, phrase: str) -> bool:
    """Whole-word match, so "sign" does not fire inside "SignalWire"."""
    return re.search(r"\b" + re.escape(phrase) + r"\b", lowered) is not None


def _intent_of(text: str) -> str | None:
    lowered = text.lower()
    for kind, words in _INTENTS:
        if any(_has(lowered, w) for w in words):
            return kind
    return None


def classify(text: str) -> str:
    """The buyer's intent for this segment. The last question decides when it
    names one (that is what the rep must answer); otherwise the whole
    segment; otherwise "fallback"."""
    sentences = [s.strip() for s in re.split(r"(?<=[.?!])\s+", text) if s.strip()]
    for sentence in reversed(sentences):
        if sentence.endswith("?"):
            kind = _intent_of(sentence)
            if kind:
                return kind
            break
    return _intent_of(text) or "fallback"


def _take_line(st: dict, kind: str) -> str:
    lines = sample_data.COACH_LINES[kind]
    i = st["next"].get(kind, 0)
    st["next"][kind] = i + 1
    # Past the last line for an intent, move on to fallback discovery rather
    # than repeat; past the last fallback, cycle.
    if i < len(lines):
        return lines[i]
    if kind != "fallback":
        return _take_line(st, "fallback")
    return lines[i % len(lines)]


def rep_spoke(app, call_id: str) -> None:
    """The rep answered: the buyer's next segment opens a new turn."""
    st = _calls(app).get(call_id)
    if st:
        st["open"] = False


def on_buyer_segment(app, call_id: str, text: str, received_at: float,
                     opener_shown: bool = False) -> dict | None:
    """Feed one final buyer segment. Returns the card to send, or None.

    The card is {"turn_id", "kind", "content", "replace"}: `replace` is True
    when it sharpens the card already on screen for this turn.
    """
    st = _state(app, call_id)
    gap = received_at - st["last_buyer_at"] if st["last_buyer_at"] else None
    st["last_buyer_at"] = received_at
    kind = classify(text)
    if not st["open"] or (gap is not None and gap >= _NEW_TURN_GAP_S):
        st.update(open=True, turn=st["turn"] + 1, refines=0, turn_at=received_at, seen=set())
        if st["turn"] == 1 and kind == "fallback" and opener_shown:
            # The buyer's greeting: the rep's line is the opener the sink put
            # up on `start`. Re-sending the same text adopts that card as this
            # turn's, so the panel shows no second card.
            kind, line = "opening", sample_data.opener()
        else:
            line = _take_line(st, kind)
        st["kind"], st["line"] = kind, line
        return {"turn_id": f"{call_id}:{st['turn']}", "kind": kind,
                "content": line, "replace": False}
    # Same turn: sharpen only toward a more specific intent.
    if st["refines"] >= _MAX_REFINES or _RANK[kind] >= _RANK[st["kind"]]:
        return None
    st["refines"] += 1
    st["kind"] = kind
    st["line"] = _take_line(st, kind)
    return {"turn_id": f"{call_id}:{st['turn']}", "kind": kind,
            "content": st["line"], "replace": True}


def insight_frame(call_id: str | None, card: dict, latency_ms: int | None) -> dict:
    """Same shape as the opener frame, so the panel renders it through its
    existing insight path; `turn_id`/`replace` tell it to update in place."""
    from models import utcnow
    frame = {"call_id": call_id, "type": "insight", "content": card["content"],
             "ts": utcnow().isoformat(), "source": "turn", "kind": card["kind"],
             "turn_id": card["turn_id"], "replace": card["replace"]}
    if latency_ms is not None:
        frame["latency_ms"] = latency_ms
    return frame


# ------------------------------------------------------------------ timing

def mark(app, call_id: str | None, stage: str, **extra) -> int | None:
    """Stamp `stage` for the current turn. Returns ms since the turn's first
    buyer segment arrived, or None when no turn has started for this call.
    Only the first stamp of each stage per turn is logged, so a burst of
    frames reads as one number."""
    if app is None or not call_id:
        return None
    st = _calls(app).get(call_id)
    if not st or st["turn_at"] is None:
        return None
    now = time.time()
    ms = int((now - st["turn_at"]) * 1000)
    if stage in st["seen"]:
        return ms
    st["seen"].add(stage)
    record = {"call_id": call_id, "turn": st["turn"], "stage": stage, "ms": ms, "at": now, **extra}
    log.info("sidecar.timing call=%s turn=%s %s=+%dms %s", call_id, st["turn"], stage, ms,
             " ".join(f"{k}={v}" for k, v in extra.items()))
    path = os.getenv("SIDECAR_TIMING_LOG")
    if path:
        try:
            with open(path, "a") as f:
                f.write(json.dumps(record, default=str) + "\n")
        except OSError:
            pass
    return ms
