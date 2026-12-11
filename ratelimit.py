"""Sliding-window rate limiting keyed on values the client cannot reset.

The per-session token quota alone is bypassable: the sw_session cookie is
attacker-supplied, so a client that discards cookies gets a fresh session
(and fresh quota) on every request. These windows key on client IP and on
the whole process, so quota survives cookie resets. In-memory by design:
the app is a single process (see README deploy notes).
"""
from collections import deque
from datetime import datetime, timedelta, timezone

from fastapi import Request


class SlidingWindow:
    def __init__(self, limit: int, window: timedelta):
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque] = {}

    def _prune(self, key: str) -> deque | None:
        dq = self._hits.get(key)
        if dq is None:
            return None
        now = datetime.now(timezone.utc)
        while dq and now - dq[0] >= self.window:
            dq.popleft()
        if not dq:
            del self._hits[key]
            return None
        return dq

    def check(self, key: str) -> bool:
        """True when key is under its limit. Does not record a hit."""
        dq = self._prune(key)
        return dq is None or len(dq) < self.limit

    def hit(self, key: str) -> None:
        self._hits.setdefault(key, deque()).append(datetime.now(timezone.utc))


KNOWLEDGE_IP_LIMIT = 300
# Chess board requests that can start Stockfish (new game, move, analysis),
# per token window. A whole game is ~40 moves plus an eval per position in
# Learn mode, so this is many games an hour per IP while capping what one
# client can make the shared box think.
CHESS_IP_LIMIT = 600
CHESS_GLOBAL_LIMIT = 6000


def limiters(request: Request) -> dict:
    """The app's shared SlidingWindows, keyed on IP/process rather than the
    attacker-supplied session cookie. Stored on app.state so each
    create_server() (each test app) gets fresh counters instead of sharing
    module-level singletons.
    """
    st = request.app.state
    if not hasattr(st, "rate_limiters"):
        s = st.settings
        window = timedelta(minutes=s.token_rate_window_minutes)
        st.rate_limiters = {
            "token_ip": SlidingWindow(s.token_ip_rate_limit, window),
            "token_global": SlidingWindow(s.token_global_rate_limit, window),
            "events_ip": SlidingWindow(s.events_rate_limit, window),
            "events_global": SlidingWindow(s.events_global_rate_limit, window),
            "chat_ip": SlidingWindow(s.chat_ip_rate_limit, window),
            "chat_global": SlidingWindow(s.chat_global_rate_limit, window),
            # /staging/knowledge/search is public so attendees' own agents can
            # use it; a search is cheap, so the cap only stops scraping.
            "knowledge_ip": SlidingWindow(KNOWLEDGE_IP_LIMIT, window),
            "chess_ip": SlidingWindow(CHESS_IP_LIMIT, window),
            "chess_global": SlidingWindow(CHESS_GLOBAL_LIMIT, window),
        }
    return st.rate_limiters


def client_ip(request: Request) -> str:
    """Best client identity available behind the host's reverse proxy."""
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
