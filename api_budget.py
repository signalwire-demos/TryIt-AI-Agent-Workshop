"""Process-wide hourly budgets for the paid third-party APIs the demos call.

The agent routes are public by design (see README, "This repo is public"), and
a SWAIG call carries whatever call id the caller invents. So a per-call or
per-session limit bounds nothing; the only limit an attacker cannot step
around is one on the whole process. Each demo checks `allow()` right before an
outbound request and, when the budget is spent, takes the same path it already
takes when that API fails.

Budgets are calls per rolling hour. Override one with
API_BUDGET_<PROVIDER>_PER_HOUR (e.g. API_BUDGET_GOOGLE_MAPS_PER_HOUR=600).
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import deque

log = logging.getLogger(__name__)

WINDOW_SECONDS = 3600

# Sized for a busy public demo plus a full workshop room, with headroom.
DEFAULTS = {
    "google_maps": 300,   # Cabby address lookups + fares, HouseCall geocoding
    "tmdb": 3000,         # Cinebot (free, but rate-limited by TMDB)
    "rapidapi": 100,      # Santa product photos
    "trestle": 60,        # HouseCall phone enrichment
}

_lock = threading.Lock()
_calls: dict[str, deque] = {}
_warned_at: dict[str, float] = {}


def limit(provider: str) -> int:
    raw = os.getenv(f"API_BUDGET_{provider.upper()}_PER_HOUR", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            log.warning("ignoring non-numeric API_BUDGET_%s_PER_HOUR=%r",
                        provider.upper(), raw)
    return DEFAULTS[provider]


def allow(provider: str, now: float | None = None) -> bool:
    """Record one call against `provider` and say whether it may proceed."""
    now = time.monotonic() if now is None else now
    cap = limit(provider)
    with _lock:
        q = _calls.setdefault(provider, deque())
        while q and now - q[0] >= WINDOW_SECONDS:
            q.popleft()
        if len(q) < cap:
            q.append(now)
            return True
        # One warning per provider per window, not one per refused call.
        if now - _warned_at.get(provider, -WINDOW_SECONDS) >= WINDOW_SECONDS:
            _warned_at[provider] = now
            log.warning("%s budget of %d calls/hour is spent; refusing further "
                        "calls until the window rolls over", provider, cap)
        return False


def reset() -> None:
    """Tests only."""
    with _lock:
        _calls.clear()
        _warned_at.clear()
