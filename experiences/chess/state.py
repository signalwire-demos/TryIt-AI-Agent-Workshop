"""Per-visitor chess games, bounded.

Upstream (signalwire-demos/chess app.py, c36cd07) keeps every game in one
module dict keyed by a 12-hex id the page creates, and when a voice call
cannot name its game it falls back to "the most recently created game" -- on
a public site that hands one visitor's call another visitor's board. Here:

  * A game id is 128 random bits (secrets.token_hex(16)). The page creates
    its game over REST and sends the id on the dial (userVariables.game_id);
    the agent copies it into that call's global_data, and the call is bound
    to it. A call that names no known game gets a fresh game of its own,
    bound to its call id. There is no "latest game" fallback anywhere.
  * Memory is bounded: a game idle for TTL is dropped, and past MAX_GAMES
    the least recently used go; call bindings are bounded the same way and
    die with their game. Reading never creates a game.
  * Every mutation of a game happens under that game's own lock
    (`with locked(gid) as st:`), so a spoken move and a click on the same
    board are applied one after the other.
  * Moves Sigmond has not narrated (clicks, and his replies to them) wait in
    a short per-game list instead of upstream's SQLite move log.

tryit runs exactly one web process (see the Procfile), which is what makes an
in-process store authoritative.
"""
import contextlib
import re
import secrets
import threading
import time
from collections import OrderedDict

import chess

TTL = 2 * 3600
MAX_GAMES = 1000
MAX_CALLS = 2000
MAX_PENDING = 16

_ID_RE = re.compile(r"^[0-9a-f]{32}$")

_lock = threading.Lock()
_games: "OrderedDict[str, dict]" = OrderedDict()
_calls: "OrderedDict[str, str]" = OrderedDict()


def valid_id(gid) -> bool:
    return isinstance(gid, str) and bool(_ID_RE.match(gid))


def _new_record_id():
    return secrets.token_hex(16)


def _prune(now):
    for gid in [g for g, st in _games.items() if now - st["ts"] > TTL]:
        _games.pop(gid, None)
    while len(_games) > MAX_GAMES:
        _games.popitem(last=False)
    for cid in [c for c, g in _calls.items() if g not in _games]:
        _calls.pop(cid, None)
    while len(_calls) > MAX_CALLS:
        _calls.popitem(last=False)


def fresh_state(difficulty="medium", player_color="white", player_name="", mode="game"):
    from experiences.chess.engine import DIFFICULTY
    return {
        "fen": chess.STARTING_FEN,
        "difficulty": difficulty if difficulty in DIFFICULTY else "medium",
        "player_color": "black" if str(player_color).lower().startswith("b") else "white",
        "player_name": player_name or "",
        "mode": "learn" if str(mode).lower().startswith("learn") else "game",
        "history": [],               # SAN strings, in order
        "captured_by_white": [],     # piece symbols White has captured
        "captured_by_black": [],
        "game_over": False,
        "resigned": False,
        "result": None,
        "pending": [],               # [{"san", "source"}] not yet narrated
        "counts": {},                # moves by source, for the leaderboard row
        "record_id": _new_record_id(),   # leaderboard row; new for every new game
        "created": time.time(),
    }


def create(difficulty="medium", player_color="white", player_name="", mode="game",
           call_id=None):
    """A new game under a new id. Returns the id."""
    gid = secrets.token_hex(16)
    st = fresh_state(difficulty, player_color, player_name, mode)
    st.update({"game_id": gid, "ts": time.time(), "lock": threading.RLock(),
               "call_id": call_id})
    with _lock:
        _games[gid] = st
        if call_id:
            _calls[str(call_id)] = gid
        _prune(time.time())
    return gid


def reset(gid, difficulty="medium", player_color="white", player_name="", mode="game"):
    """Start a new game under an existing id (the page's New game button and
    the new_game tool), keeping the call bound to it. False if unknown."""
    with locked(gid) as st:
        if st is None:
            return False
        keep = {k: st.get(k) for k in ("game_id", "lock", "call_id")}
        st.clear()
        st.update(fresh_state(difficulty, player_color, player_name, mode))
        st.update(keep)
        st["ts"] = time.time()
        return True


def exists(gid) -> bool:
    if not valid_id(gid):
        return False
    with _lock:
        _prune(time.time())
        return gid in _games


@contextlib.contextmanager
def locked(gid):
    """Yield the game (or None) with its lock held. Touches it for the LRU."""
    st = None
    if valid_id(gid):
        with _lock:
            _prune(time.time())
            st = _games.get(gid)
            if st is not None:
                _games.move_to_end(gid)
                st["ts"] = time.time()
    if st is None:
        yield None
        return
    with st["lock"]:
        yield st
        st["ts"] = time.time()


def bind_call(call_id, gid):
    """Bind a live call to a game, and remember the call on the game so a
    click can be pushed to it. No-op for an unknown game."""
    if not call_id or not valid_id(gid):
        return False
    with _lock:
        st = _games.get(gid)
        if st is None:
            return False
        _calls[str(call_id)] = gid
        _calls.move_to_end(str(call_id))
        st["call_id"] = str(call_id)
        return True


def game_for_call(call_id):
    if not call_id:
        return None
    with _lock:
        _prune(time.time())
        gid = _calls.get(str(call_id))
        return gid if gid in _games else None


def queue_unnarrated(st, san, source):
    st["pending"].append({"san": san, "source": source})
    del st["pending"][:-MAX_PENDING]


def take_unnarrated(st):
    rows, st["pending"] = st["pending"], []
    return rows


def clear():
    """Tests only."""
    with _lock:
        _games.clear()
        _calls.clear()
