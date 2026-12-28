"""Stockfish, bounded for a shared public box.

Ported from signalwire-demos/chess app.py (reviewed at c36cd07): the
difficulty table, engine_reply, best_moves, position_eval, analyze_move and
coach_note. tryit changes:

  * The binary is resolved per call: STOCKFISH_PATH, then PATH, then where
    Heroku's apt buildpack unpacks it on Dokku (/app/.apt/usr/games, which is
    not on PATH), then Debian's /usr/games. Missing everywhere is an
    EngineError, not a crash.
  * Every engine is configured Threads=1 and a small Hash, think time is
    clamped (MAX_MOVE_SECONDS, MAX_ANALYSIS_SECONDS) and python-chess's own
    command timeout bounds a hung process. At most ENGINE_SLOTS engines run
    at once across every visitor; a caller that cannot get a slot in
    SLOT_WAIT_SECONDS gets an EngineError.
  * engine_reply raises EngineError instead of upstream's random-legal-move
    fallback. The caller turns it into a spoken error and leaves the board
    unchanged, so a failed engine is audible, not a silently bad opponent.
    The analysis helpers (hint, coaching, the eval bar) stay best-effort and
    return None/[] on any failure, as upstream's do.
"""
import logging
import os
import shutil
import threading

import chess
import chess.engine

logger = logging.getLogger(__name__)

# level -> (Stockfish "Skill Level" 0-20, think seconds). Upstream's table.
DIFFICULTY = {
    "beginner": (0, 0.05),
    "easy":     (3, 0.10),
    "medium":   (8, 0.20),
    "hard":     (14, 0.40),
    "master":   (20, 0.80),
}
DIFFICULTY_ORDER = ["beginner", "easy", "medium", "hard", "master"]

# Hard ceilings, whatever the table or the environment says.
MAX_MOVE_SECONDS = 2.0
MAX_ANALYSIS_SECONDS = 1.0
ANALYSIS_TIME = min(MAX_ANALYSIS_SECONDS,
                    max(0.05, float(os.environ.get("CHESS_ANALYSIS_TIME", "0.35") or 0.35)))
ENGINE_OPTIONS = {"Threads": 1, "Hash": 16}
# python-chess adds the search time to this for each command, so a process
# that stops answering is killed instead of holding a worker thread.
COMMAND_TIMEOUT = 5.0
ENGINE_SLOTS = 2
SLOT_WAIT_SECONDS = 6.0

APT_STOCKFISH = "/app/.apt/usr/games/stockfish"
SYSTEM_STOCKFISH = "/usr/games/stockfish"

_slots = threading.BoundedSemaphore(ENGINE_SLOTS)


class EngineError(Exception):
    """The engine could not produce an answer (missing, busy, crashed, hung)."""


def stockfish_path():
    """The Stockfish binary to run, or None when there is none."""
    env = (os.environ.get("STOCKFISH_PATH") or "").strip()
    if env:
        return env
    found = shutil.which("stockfish")
    if found:
        return found
    for path in (APT_STOCKFISH, SYSTEM_STOCKFISH):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def think_time(level):
    _skill, seconds = DIFFICULTY.get(level, DIFFICULTY["medium"])
    return min(float(seconds), MAX_MOVE_SECONDS)


class _Engine:
    """One bounded Stockfish process, held for a single request."""

    def __init__(self):
        self.eng = None
        self.held = False

    def __enter__(self):
        path = stockfish_path()
        if not path:
            raise EngineError("stockfish not found")
        if not _slots.acquire(timeout=SLOT_WAIT_SECONDS):
            raise EngineError("engine busy")
        self.held = True
        try:
            self.eng = chess.engine.SimpleEngine.popen_uci(path, timeout=COMMAND_TIMEOUT)
            self.eng.configure(dict(ENGINE_OPTIONS))
        except Exception as e:
            self._close()
            raise EngineError(f"engine start failed: {type(e).__name__}") from None
        return self.eng

    def _close(self):
        if self.eng is not None:
            try:
                self.eng.quit()
            except Exception:
                try:
                    self.eng.close()
                except Exception:
                    pass
            self.eng = None
        if self.held:
            self.held = False
            _slots.release()

    def __exit__(self, *exc):
        self._close()
        return False


def engine_reply(board, level):
    """Stockfish's move for the side to move. Raises EngineError."""
    skill, _ = DIFFICULTY.get(level, DIFFICULTY["medium"])
    try:
        with _Engine() as eng:
            try:
                eng.configure({"Skill Level": int(skill)})
            except Exception:
                pass
            move = eng.play(board, chess.engine.Limit(time=think_time(level))).move
    except EngineError:
        raise
    except Exception as e:
        raise EngineError(f"engine failed: {type(e).__name__}") from None
    if move is None or move not in board.legal_moves:
        raise EngineError("engine returned no legal move")
    return move


def _pov_cp(score, color):
    """Centipawns from `color`'s perspective; mate mapped to a large magnitude."""
    s = score.pov(color)
    if s.is_mate():
        m = s.mate() or 0
        return (30000 - abs(m) * 10) * (1 if m > 0 else -1)
    return s.score() or 0


def _analyse(eng, board, multipv=None):
    info = eng.analyse(board, chess.engine.Limit(time=ANALYSIS_TIME), multipv=multipv)
    return info if isinstance(info, list) else [info]


def best_moves(fen, n=3):
    """Top-n candidate moves for the side to move: list of (san, cp)."""
    try:
        board = chess.Board(fen)
        if board.is_game_over():
            return []
        with _Engine() as eng:
            info = _analyse(eng, board, multipv=n)
        return [(board.san(i["pv"][0]), _pov_cp(i["score"], board.turn)) for i in info if i.get("pv")]
    except Exception as e:
        logger.info("chess best_moves unavailable: %s", e)
        return []


def position_eval(fen):
    """Eval bar + best-move arrow: {cp (white-relative), mate, best_move,
    best_san, turn, game_over}, or None when the engine is unavailable."""
    try:
        board = chess.Board(fen)
        turn = "white" if board.turn == chess.WHITE else "black"
        if board.is_game_over():
            return {"cp": None, "mate": None, "best_move": None, "best_san": None,
                    "turn": turn, "game_over": True}
        with _Engine() as eng:
            info = _analyse(eng, board)[0]
        score = info["score"].white()
        best = info["pv"][0] if info.get("pv") else None
        mate = score.mate() if score.is_mate() else None
        return {"cp": (None if mate is not None else score.score()),
                "mate": mate,
                "best_move": best.uci() if best else None,
                "best_san": board.san(best) if best else None,
                "turn": turn, "game_over": False}
    except Exception as e:
        logger.info("chess position_eval unavailable: %s", e)
        return None


def analyze_move(fen_before, played_uci):
    """Grade the played move against the engine's best, or None.
    grade is one of best, good, inaccuracy, mistake, blunder; delta is
    centipawns lost."""
    try:
        board = chess.Board(fen_before)
        played = chess.Move.from_uci(played_uci)
        if played not in board.legal_moves:
            return None
        mover = board.turn
        played_san = board.san(played)
        with _Engine() as eng:
            info = _analyse(eng, board, multipv=3)
            best_move = info[0]["pv"][0]
            best_cp = _pov_cp(info[0]["score"], mover)
            best_san = board.san(best_move)
            tops = [(board.san(i["pv"][0]), _pov_cp(i["score"], mover)) for i in info if i.get("pv")]
            after = board.copy()
            after.push(played)
            if after.is_game_over():
                pov = (chess.engine.PovScore(chess.engine.Mate(0), after.turn) if after.is_checkmate()
                       else chess.engine.PovScore(chess.engine.Cp(0), after.turn))
                played_cp = _pov_cp(pov, mover)
            else:
                info2 = _analyse(eng, after)[0]
                played_cp = -_pov_cp(info2["score"], after.turn)
        delta = max(0, best_cp - played_cp)
        if played.uci() == best_move.uci() or delta <= 15:
            grade = "best"
        elif delta <= 60:
            grade = "good"
        elif delta <= 130:
            grade = "inaccuracy"
        elif delta <= 300:
            grade = "mistake"
        else:
            grade = "blunder"
        return {"played_san": played_san, "best_san": best_san, "grade": grade,
                "delta": delta, "tops": tops}
    except Exception as e:
        logger.info("chess analyze_move unavailable: %s", e)
        return None
