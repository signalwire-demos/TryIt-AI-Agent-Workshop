"""Streaming competitor-name detection.

Text arrives a few words at a time while someone is still talking. The detector
has to fire as early as it honestly can, exactly once per mention, without
waiting for the sentence to end.

The one place it deliberately waits: when a configured name is a prefix of a
longer configured name ("Acme" and "Acme Cloud"), firing on the short one
immediately would be wrong half the time. In that case it holds for one more
token, then emits the longest name that actually matched. That is the only
delay in here, it applies only to ambiguous prefixes, and it is covered by
tests.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Iterable

# Words, optionally with an apostrophe suffix so "Acme's" tokenizes as one word.
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?")


def _normalize(word: str) -> str:
    """Lowercase and drop a possessive suffix, so Acme's matches Acme."""
    word = word.lower()
    if word.endswith("'s"):
        word = word[:-2]
    return word


def tokenize(text: str) -> list[str]:
    """Split text into normalized comparison tokens."""
    return [_normalize(m.group(0)) for m in _WORD_RE.finditer(text)]


def _tokenize_with_raw(text: str) -> list[tuple[str, str]]:
    """Tokens paired with the original text, so alerts can quote what was said."""
    return [(_normalize(m.group(0)), m.group(0)) for m in _WORD_RE.finditer(text)]


@dataclass(frozen=True)
class Mention:
    """One competitor mention, located in the conversation."""

    name: str           # the configured name, in its configured casing
    matched: str        # the words as actually spoken
    leg: str            # which call leg said it
    utterance_id: str
    token_index: int    # position of the first matched word within the utterance
    token_len: int      # number of tokens the match consumed
    at: float           # timestamp of the fragment that completed the match


@dataclass
class _Buffer:
    tokens: list[str] = field(default_factory=list)
    raw: list[str] = field(default_factory=list)
    stamps: list[float] = field(default_factory=list)
    cursor: int = 0


class CompetitorDetector:
    """Finds configured competitor names in a stream of speech fragments."""

    def __init__(self, names: Iterable[str]):
        self._names: dict[str, tuple[str, ...]] = {}
        for name in names:
            tokens = tuple(tokenize(name))
            if tokens:
                self._names[name] = tokens
        self._buffers: dict[tuple[str, str], _Buffer] = {}
        self._final_lengths: dict[tuple[str, str], int] = {}

    @property
    def names(self) -> list[str]:
        return list(self._names)

    def feed(
        self,
        *,
        leg: str,
        text: str,
        ts: float,
        utterance_id: str,
        is_final: bool = False,
    ) -> list[Mention]:
        """Add a fragment and return any mentions it completed.

        Call with is_final=True on the last fragment of an utterance so any
        held-back prefix match is flushed rather than lost.
        """
        key = (leg, utterance_id)
        buf = self._buffers.setdefault(key, _Buffer())

        for token, raw in _tokenize_with_raw(text):
            buf.tokens.append(token)
            buf.raw.append(raw)
            buf.stamps.append(ts)

        found = self._scan(buf, leg, utterance_id, is_final)

        if is_final:
            self._final_lengths[key] = len(buf.tokens)
            self._buffers.pop(key, None)
        return found

    def _scan(self, buf: _Buffer, leg: str, utterance_id: str, is_final: bool) -> list[Mention]:
        found: list[Mention] = []

        while buf.cursor < len(buf.tokens):
            start = buf.cursor
            head = buf.tokens[start]
            candidates = [(n, t) for n, t in self._names.items() if t[0] == head]

            if not candidates:
                buf.cursor += 1
                continue

            available = len(buf.tokens) - start
            window = tuple(buf.tokens[start:])

            complete = [
                (n, t)
                for n, t in candidates
                if len(t) <= available and tuple(buf.tokens[start : start + len(t)]) == t
            ]
            # A longer configured name that is still consistent with what we have.
            extendable = any(
                len(t) > available and t[:available] == window for _, t in candidates
            )

            if extendable and not is_final:
                break  # hold one more token rather than fire the shorter name

            if not complete:
                buf.cursor += 1
                continue

            name, tokens = max(complete, key=lambda pair: len(pair[1]))
            end = start + len(tokens)
            found.append(
                Mention(
                    name=name,
                    matched=" ".join(buf.raw[start:end]),
                    leg=leg,
                    utterance_id=utterance_id,
                    token_index=start,
                    token_len=len(tokens),
                    at=buf.stamps[end - 1],
                )
            )
            buf.cursor = end

        return found

    def words_after(self, leg: str, utterance_id: str, mention: Mention) -> int | None:
        """Tokens still to come after a mention, or None if the utterance is unknown.

        Meaningful only after the utterance has produced its final fragment or
        while it is still in progress; the buffer's current length is used
        while live, and the cached final length once the buffer has been
        popped by a final feed().
        """
        key = (leg, utterance_id)
        buf = self._buffers.get(key)
        total = len(buf.tokens) if buf is not None else self._final_lengths.get(key)
        if total is None:
            return None
        return max(0, total - (mention.token_index + mention.token_len))


logger = logging.getLogger(__name__)

# Two reports of the same competitor within this window are one mention.
DEDUPE_SECONDS = 8.0


@dataclass
class Alert:
    name: str
    matched: str
    leg: str
    at: float
    sources: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "matched": self.matched,
            "leg": self.leg,
            "at": self.at,
            "sources": list(self.sources),
        }


class AlertSink:
    """Collects alerts and collapses duplicates."""

    def __init__(self, dedupe_seconds: float = DEDUPE_SECONDS):
        self.dedupe_seconds = dedupe_seconds
        self.alerts: list[Alert] = []

    def record(self, *, name: str, matched: str, leg: str, at: float, source: str) -> tuple[Alert, bool]:
        """Add a mention. Returns (alert, is_new)."""
        existing = self._recent(name, at)
        if existing is not None:
            if source not in existing.sources:
                existing.sources.append(source)
            return existing, False

        alert = Alert(name=name, matched=matched, leg=leg, at=at, sources=[source])
        self.alerts.append(alert)
        logger.info("competitor mentioned: %s (%s)", name, source)
        return alert, True

    def _recent(self, name: str, at: float) -> Alert | None:
        for alert in reversed(self.alerts):
            if alert.name == name and abs(at - alert.at) <= self.dedupe_seconds:
                return alert
        return None

    def as_json(self) -> str:
        return json.dumps([a.as_dict() for a in self.alerts], indent=2)


def default_competitors() -> list[str]:
    env = os.getenv("SIDECAR_COMPETITORS", "").strip()
    if env:
        return [n.strip() for n in env.split(",") if n.strip()]
    try:
        from experiences.sidecar import sample_data
        return list(sample_data.COMPETITORS.keys())
    except Exception:
        return ["Acme Cloud", "Acme", "Northwind", "Contoso Voice", "Globex"]


def alert_frame(call_id: str, alert: Alert, words_to_come: int | None) -> dict:
    """Wire frame for a new (or updated) competitor alert."""
    frame = alert.as_dict()
    frame["type"] = "competitor_alert"
    frame["call_id"] = call_id
    frame["words_to_come"] = words_to_come
    return frame


def position_frame(call_id: str, alert: Alert, words_to_come: int | None) -> dict:
    """Wire frame for a position update on an already-reported alert."""
    return {
        "type": "competitor_alert_position",
        "call_id": call_id,
        "name": alert.name,
        "at": alert.at,
        "words_to_come": words_to_come,
    }


# Demo-scale safeguard, same reasoning as routes/sidecar_api.py's
# _session_for_call/_mark_greeted caches: nothing here ever expires a call
# that never gets a `stop`/`final` (a dropped relay, a crashed leg), so
# without a cap this dict grows one entry per call forever. Plain dicts are
# insertion-ordered, so the oldest entry is always the current first key.
_MAX_CALLS = 200


def call_state(app, call_id: str) -> dict:
    """Per-call detector/sink/pending state, created on first use.

    Stored on app.state.sidecar_detectors, keyed by call_id, so repeated
    calls for the same call_id reuse the same detector and sink. Evicts the
    oldest call once the store would otherwise grow past _MAX_CALLS.
    """
    store = getattr(app.state, "sidecar_detectors", None)
    if store is None:
        store = {}
        app.state.sidecar_detectors = store

    state = store.get(call_id)
    if state is None:
        if len(store) >= _MAX_CALLS:
            # Oldest-by-insertion is a proxy for "least likely still active",
            # not a guarantee -- so this explicitly never picks call_id
            # itself as the victim. call_id can't already be a store key
            # here (state is None), so this is a defensive guard against a
            # future change to this function, not a case reachable today:
            # the call this function is about to create state FOR must never
            # be the one that gets evicted to make room for it.
            victim = next((k for k in store if k != call_id), None)
            if victim is not None:
                store.pop(victim, None)
        state = {
            "detector": CompetitorDetector(default_competitors()),
            "sink": AlertSink(),
            "pending": [],
        }
        store[call_id] = state
    return state


def peek_state(app, call_id: str) -> dict | None:
    """Look up existing per-call state without creating it.

    Used by the `flag_competitor` tool path: a mention the coach model
    catches for a call the text detector has never seen (e.g. state already
    evicted, or the call somehow has no `start` on record) should be a
    no-op, not a fresh entry that call_state's own `stop`/`final` cleanup
    will never see because the sink never created it for that reason.
    """
    store = getattr(app.state, "sidecar_detectors", None)
    if store is None:
        return None
    return store.get(call_id)


_current_app = None


def bind_app(app) -> None:
    """Register the FastAPI app so current_app() can find it later."""
    global _current_app
    _current_app = app


def current_app():
    """Return the app most recently bound with bind_app(), or None."""
    return _current_app
