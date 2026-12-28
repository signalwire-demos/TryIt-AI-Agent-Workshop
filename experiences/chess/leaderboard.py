"""Chess leaderboard on tryit's database (models.ChessGame).

Scoring is upstream's (signalwire-demos/chess app.py game_points and
db_leaderboard, c36cd07): +5 for finishing a game; a win adds difficulty x 10
plus a speed bonus round(difficulty x 40 / plies); a draw adds difficulty x 3;
difficulty weights beginner 1, easy 2, medium 3, hard 5, master 8. Sigmond's
own record mirrors every finished game, named or guest. Standings sort by
points, then wins, win rate and games.

tryit changes: rows live in the app database instead of /tmp/chess.db (which
every deploy wiped), one row per game rather than one per move, and player
names come from visitors, so clean_name() validates them before they are
stored. The pages escape names again on output. Every database call is
best-effort: a failed write never breaks a move.
"""
import logging
import time
import unicodedata
from datetime import datetime, timezone

import db as dbmod

logger = logging.getLogger(__name__)

DIFF_WEIGHT = {"beginner": 1, "easy": 2, "medium": 3, "hard": 5, "master": 8}
NAME_MAX = 32
_NAME_PUNCT = set(" .'-_")


def clean_name(raw):
    """A visitor-supplied player name, normalised, or None if not allowed.

    Allowed: letters and digits in any script, spaces, and . ' - _, up to
    NAME_MAX characters after whitespace is collapsed. "" means guest.
    Anything else (markup, control characters, emoji, overlong) is refused
    rather than silently rewritten into something the visitor did not type.
    """
    if raw is None:
        return ""
    if not isinstance(raw, str):
        return None
    name = unicodedata.normalize("NFC", " ".join(raw.split()))
    if not name:
        return ""
    if len(name) > NAME_MAX:
        return None
    for ch in name:
        if ch in _NAME_PUNCT:
            continue
        if unicodedata.category(ch)[0] in ("L", "N") or unicodedata.category(ch) == "Mn":
            continue
        return None
    return name


def game_points(difficulty, plies, outcome):
    """Points a single finished game is worth (upstream's scoring)."""
    w = DIFF_WEIGHT.get(difficulty, 3)
    pts = 5.0
    if outcome == "win":
        pts += w * 10
        pts += round(w * 40 / max(plies, 1))   # quick mate >> long grind
    elif outcome == "draw":
        pts += w * 3
    return pts


def _session():
    return dbmod.SessionLocal() if dbmod.SessionLocal is not None else None


def record(st):
    """Upsert the leaderboard row for a game. Never raises.

    Nothing is written for a game with no move and no result, so a page load
    (which creates a game) leaves no row behind.
    """
    plies = len(st.get("history") or [])
    if not plies and not st.get("result"):
        return
    s = _session()
    if s is None:
        return
    from models import ChessGame
    counts = st.get("counts") or {}
    try:
        row = s.get(ChessGame, st["record_id"])
        if row is None:
            row = ChessGame(id=st["record_id"],
                            created_at=datetime.fromtimestamp(
                                st.get("created") or time.time(), timezone.utc))
            s.add(row)
        row.player_name = st.get("player_name") or ""
        row.difficulty = st.get("difficulty") or "medium"
        row.player_color = st.get("player_color") or "white"
        row.result = st.get("result")
        row.plies = plies
        row.voice_moves = int(counts.get("voice", 0))
        row.click_moves = int(counts.get("click", 0))
        row.engine_moves = int(counts.get("engine", 0))
        row.updated_at = datetime.now(timezone.utc)
        s.commit()
    except Exception:
        s.rollback()
        logger.exception("chess leaderboard write failed")
    finally:
        s.close()


def _rows():
    s = _session()
    if s is None:
        return []
    from models import ChessGame
    try:
        return [(r.player_name or "", r.difficulty, r.player_color, r.result,
                 r.created_at, r.plies or 0)
                for r in s.query(ChessGame).all()]
    except Exception:
        logger.exception("chess leaderboard read failed")
        return []
    finally:
        s.close()


def _epoch(dt):
    if dt is None:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def standings():
    """Per-player standings plus Sigmond's (the house) mirrored record."""
    def blank(name):
        return {"name": name, "games": 0, "wins": 0, "losses": 0, "draws": 0,
                "in_progress": 0, "points": 0.0, "best_win": None, "last_played": 0}

    agg = {}
    sig = {"name": "Sigmond", "is_ai": True, "games": 0, "wins": 0, "losses": 0,
           "draws": 0, "points": 0.0}
    for name, diff, color, result, created, n in _rows():
        created = _epoch(created)
        decisive = result in ("1-0", "0-1")
        draw = bool(result) and result.startswith("1/2")

        if not (decisive or draw):
            if name:                          # in progress: counts as a game, no points
                a = agg.setdefault(name, blank(name))
                a["games"] += 1
                a["in_progress"] += 1
                a["last_played"] = max(a["last_played"], created)
            continue

        user_won = decisive and ((result == "1-0" and color == "white") or
                                 (result == "0-1" and color == "black"))
        user_outcome = "draw" if draw else ("win" if user_won else "loss")
        sig_outcome = "draw" if draw else ("loss" if user_won else "win")

        sig["games"] += 1
        sig["draws" if draw else ("losses" if user_won else "wins")] += 1
        sig["points"] += game_points(diff, n, sig_outcome)

        if not name:
            continue
        a = agg.setdefault(name, blank(name))
        a["games"] += 1
        a["last_played"] = max(a["last_played"], created)
        a["points"] += game_points(diff, n, user_outcome)
        if user_outcome == "win":
            a["wins"] += 1
            if DIFF_WEIGHT.get(diff, 0) > DIFF_WEIGHT.get(a["best_win"] or "", 0):
                a["best_win"] = diff
        elif user_outcome == "loss":
            a["losses"] += 1
        else:
            a["draws"] += 1

    players = list(agg.values())
    for a in players:
        decided = a["wins"] + a["losses"] + a["draws"]
        a["win_pct"] = round(100 * a["wins"] / decided, 1) if decided else 0.0
        a["points"] = round(a["points"], 1)
    players.sort(key=lambda x: (-x["points"], -x["wins"], -x["win_pct"], -x["games"]))
    for i, p in enumerate(players, 1):
        p["rank"] = i

    sdec = sig["wins"] + sig["losses"] + sig["draws"]
    sig["win_pct"] = round(100 * sig["wins"] / sdec, 1) if sdec else 0.0
    sig["points"] = round(sig["points"], 1)
    return {"players": players, "sigmond": sig, "updated": time.time()}


def stats():
    """Aggregate move statistics (voice vs click vs engine, results). No names."""
    s = _session()
    out = {"games": 0, "total_moves": 0,
           "moves_by_source": {"voice": 0, "click": 0, "engine": 0}, "results": {}}
    if s is None:
        return out
    from models import ChessGame
    try:
        for r in s.query(ChessGame).all():
            out["games"] += 1
            out["total_moves"] += r.plies or 0
            out["moves_by_source"]["voice"] += r.voice_moves or 0
            out["moves_by_source"]["click"] += r.click_moves or 0
            out["moves_by_source"]["engine"] += r.engine_moves or 0
            key = r.result or "in_progress"
            out["results"][key] = out["results"].get(key, 0) + 1
    except Exception:
        logger.exception("chess stats read failed")
    finally:
        s.close()
    return out
