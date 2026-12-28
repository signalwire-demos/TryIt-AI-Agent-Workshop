"""Per-move GIFs: a bounded render-spec queue and a bounded bytes cache.

Upstream's attach_gif/get_gif_bytes (c36cd07): a move records only a render
SPEC (start position, the moves, orientation) and stamps its id on the game;
the ~400 ms Pillow render happens lazily on the first GET, so it never sits
on the move path. Both maps are LRU-capped in memory; nothing is written to
disk. Ids are 96 random bits, so one visitor cannot enumerate another's.
"""
import logging
import re
import secrets
import threading
from collections import OrderedDict

logger = logging.getLogger(__name__)

JOB_CAP = 200          # render specs (a few hundred bytes each)
GIF_CAP = 60           # rendered GIFs (tens of KB each)

_ID_RE = re.compile(r"^[0-9a-f]{24}$")
_lock = threading.Lock()
_jobs: "OrderedDict[str, tuple]" = OrderedDict()
_gifs: "OrderedDict[str, bytes]" = OrderedDict()


def valid_id(gid) -> bool:
    return isinstance(gid, str) and bool(_ID_RE.match(gid))


def attach_gif(st, fen_before, ucis):
    if not ucis:
        return
    gid = secrets.token_hex(12)
    with _lock:
        _jobs[gid] = (fen_before, list(ucis), st.get("player_color", "white"))
        while len(_jobs) > JOB_CAP:
            _jobs.popitem(last=False)
    st["last_gif"] = gid


def get_gif_bytes(gid):
    """Rendered GIF bytes for an id, rendering (and caching) on first request."""
    if not valid_id(gid):
        return None
    with _lock:
        if gid in _gifs:
            _gifs.move_to_end(gid)
            return _gifs[gid]
        job = _jobs.get(gid)
    if not job:
        return None
    try:
        from experiences.chess.chessgif import render_move_gif
        data = render_move_gif(*job)
    except Exception:
        logger.exception("chess gif render failed")
        data = None
    if data:
        with _lock:
            _gifs[gid] = data
            while len(_gifs) > GIF_CAP:
                _gifs.popitem(last=False)
    return data


def clear():
    """Tests only."""
    with _lock:
        _jobs.clear()
        _gifs.clear()
