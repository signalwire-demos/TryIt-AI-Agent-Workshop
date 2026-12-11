"""Chess rules, spoken-move resolution and the shared move path.

Ported from signalwire-demos/chess app.py (reviewed at c36cd07). The spoken
move vocabulary, resolve_spoken()/parse_move() (upstream's latest commit:
match the words against the board's own legal moves, and ask when they fit
more than one), spoken_move(), the glossary, the board payload and
do_player_then_engine() are upstream's.

tryit changes:
  * A game is a state dict from experiences/chess/state.py; every call here
    runs under that game's lock (state.locked), so a voice move and a click
    on the same game cannot interleave.
  * The engine is computed on a copy BEFORE anything is applied. If it fails,
    the player's move is not played and the reply is a spoken error, so the
    board never ends up waiting on an engine move that is not coming.
  * Upstream's SQLite move log becomes an in-memory list of moves Sigmond has
    not narrated yet (state["pending"], capped), and the leaderboard row is
    written through experiences/chess/leaderboard.py.
  * Each payload carries the game id, so a page whose game was evicted adopts
    the one its call is actually playing.
"""
import re

import chess

from experiences.chess import engine, leaderboard, state as store
from experiences.chess.gifs import attach_gif

START_FEN = chess.STARTING_FEN

PIECE_VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3,
               chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 0}
PIECE_WORD = {"pawn": chess.PAWN, "knight": chess.KNIGHT, "bishop": chess.BISHOP,
              "rook": chess.ROOK, "queen": chess.QUEEN, "king": chess.KING}
PROMO_WORD = {"queen": chess.QUEEN, "rook": chess.ROOK,
              "bishop": chess.BISHOP, "knight": chess.KNIGHT}
PROMO_LETTER = {"q": chess.QUEEN, "r": chess.ROOK, "b": chess.BISHOP, "n": chess.KNIGHT}

_SPOKEN_PIECE = {"N": "knight", "B": "bishop", "R": "rook", "Q": "queen", "K": "king"}

ENGINE_TROUBLE = ("My engine didn't answer just now, so nothing was played. "
                  "Please try that move again in a moment.")

CHESS_GLOSSARY = {
    "castle": "a special move where the king moves two squares toward a rook and the rook jumps to the king's other side; say 'castle kingside' or 'castle queenside'",
    "castling": "a special move where the king moves two squares toward a rook and the rook jumps to the king's other side",
    "en passant": "a special pawn capture: if a pawn moves two squares and lands beside your pawn, you may capture it as if it moved only one",
    "check": "your king is under attack and you must get out of it this move",
    "checkmate": "the king is in check and cannot escape - the game is over",
    "stalemate": "the player to move has no legal move but is not in check - the game is a draw",
    "pin": "a piece can't move because doing so would expose a more valuable piece behind it",
    "fork": "one piece attacks two enemy pieces at once",
    "promotion": "when a pawn reaches the far side it becomes a queen, rook, bishop, or knight",
    "rank": "a horizontal row of the board, numbered 1 to 8",
    "file": "a vertical column of the board, lettered a to h",
    "fianchetto": "developing a bishop to the long diagonal via g2/b2 (or g7/b7)",
}


def spoken_move(san):
    """SAN as a naturally pronounced phrase so TTS says it right, e.g.
    'Nc4' -> 'knight to c4', 'exd5' -> 'e takes d5', 'Bxf7+' -> 'bishop takes
    f7, check', 'O-O' -> 'castle kingside', 'e8=Q' -> 'pawn to e8 promoting
    to queen'."""
    if not san:
        return ""
    s = str(san).strip()
    suffix = ""
    if s.endswith("#"):
        suffix, s = ", checkmate", s[:-1]
    elif s.endswith("+"):
        suffix, s = ", check", s[:-1]
    low = s.lower()
    if low in ("o-o", "0-0"):
        return "castle kingside" + suffix
    if low in ("o-o-o", "0-0-0"):
        return "castle queenside" + suffix
    promo = ""
    m = re.search(r"=([QRBNqrbn])$", s)
    if m:
        promo = " promoting to " + _SPOKEN_PIECE[m.group(1).upper()]
        s = s[:m.start()]
    capture = "x" in s
    if s[:1] in _SPOKEN_PIECE:                       # piece move
        piece, body = _SPOKEN_PIECE[s[0]], s[1:].replace("x", "")
        dest, dis = body[-2:], body[:-2]
        words = [piece] + ([" ".join(dis)] if dis else []) + ["takes" if capture else "to", dest]
    else:                                            # pawn move
        body = s.replace("x", "")
        dest, dis = body[-2:], body[:-2]
        words = ([dis, "takes", dest] if capture else ["pawn", "to", dest])
    return " ".join(w for w in words if w) + promo + suffix


def coach_note(fen_before, played_uci):
    """A concise coaching instruction for Sigmond to deliver, or None."""
    a = engine.analyze_move(fen_before, played_uci)
    if not a:
        return None
    ps, bs, g = spoken_move(a["played_san"]), spoken_move(a["best_san"]), a["grade"]
    if g == "best":
        return (f"COACHING (learn mode): the player's move {ps} is the engine's top choice — excellent. "
                "Praise it warmly and in one sentence say why it's strong. Say moves naturally (e.g. 'knight to c4').")
    label = {"good": "a solid move", "inaccuracy": "a slight inaccuracy",
             "mistake": "a mistake", "blunder": "a blunder"}[g]
    return (f"COACHING (learn mode): the player's move {ps} is {label} (about {a['delta']} centipoints "
            f"worse than best). The stronger move was {bs}. Kindly point this out, explain in one short "
            f"sentence what {bs} achieves that {ps} misses, and encourage them. Say moves naturally (e.g. 'knight to c4').")


# ── spoken-move resolution (upstream c36cd07) ────────────────────────────────
# Speech recognition writes squares many ways: "d4", "d 4", "dee four",
# "delta 4", "d-four". Fold every file-word + rank-word pair into "d4" before
# matching, so "pawn to d four" means what "pawn to d4" means. Only a pair is
# rewritten: a lone "a" or "be" stays an ordinary word.
_FILE_WORDS = {
    "a": "a", "ay": "a", "alpha": "a", "alfa": "a",
    "b": "b", "bee": "b", "be": "b", "bravo": "b",
    "c": "c", "cee": "c", "see": "c", "sea": "c", "charlie": "c",
    "d": "d", "dee": "d", "delta": "d",
    "e": "e", "ee": "e", "echo": "e",
    "f": "f", "ef": "f", "eff": "f", "foxtrot": "f",
    "g": "g", "gee": "g", "golf": "g",
    "h": "h", "aitch": "h", "hotel": "h",
}
_RANK_WORDS = {
    "1": "1", "one": "1", "won": "1",
    "2": "2", "two": "2",
    "3": "3", "three": "3",
    "4": "4", "four": "4", "for": "4", "fore": "4",
    "5": "5", "five": "5",
    "6": "6", "six": "6",
    "7": "7", "seven": "7",
    "8": "8", "eight": "8", "ate": "8",
}
_SPOKEN_SQUARE_RE = re.compile(
    r"\b(" + "|".join(sorted(_FILE_WORDS, key=len, reverse=True)) + r")\s*[-.]?\s*("
    + "|".join(sorted(_RANK_WORDS, key=len, reverse=True)) + r")\b")


def fold_spoken_squares(text):
    """'pawn to dee four' -> 'pawn to d4' (lower-case text in, same out)."""
    return _SPOKEN_SQUARE_RE.sub(lambda m: _FILE_WORDS[m.group(1)] + _RANK_WORDS[m.group(2)], text)


_SQUARE_RE = re.compile(r"\b([a-h])\s?([1-8])\b")
_CAPTURE_RE = re.compile(r"\b(takes?|taking|took|captures?|capturing|x)\b")
_PIECE_RE = re.compile(r"\b(pawn|knight|bishop|rook|queen|king)\b")
# A square right after a direction word is the destination; anything else is
# where the piece came from. Covers "to f3", "takes the pawn on e5", "x d5".
_DEST_RE = re.compile(
    r"\b(?:to|onto|takes?|captures?|x)\s+(?:the\s+)?(?:\w+\s+)?(?:on|at\s)?\s*([a-h])\s?([1-8])\b")
_PROMO_RES = (
    r"=\s*([qrbn])\b",
    r"\bpromot\w*\s+(?:in)?to\s+(?:a\s+)?(queen|rook|bishop|knight)\b",
    r"\bpromot\w*\s+(?:a\s+)?(queen|rook|bishop|knight)\b",
    r"\b[a-h]\s?[18]\b[\s,]+(?:a\s+)?(queen|rook|bishop|knight)\b",
)


def resolve_spoken(board, text):
    """Match spoken English against the board's own legal moves.

    Rebuilding SAN from the words cannot carry what a player actually says -
    which rook, which pawn captures, what they promote to - so every near miss
    came back as 'illegal'. Filtering the legal list keeps all of it, and a
    phrase that still fits two moves is returned as a list so we can ask
    instead of refusing. Returns (move, alternatives)."""
    t = " " + re.sub(r"[^a-z0-9=\s']", " ", str(text).lower()) + " "
    t = fold_spoken_squares(t)
    t = re.sub(r"\b(king|queen)'?s\b(?=\s+\w)", " ", t)   # "king's pawn" names a file

    promo, promo_span = None, (-1, -1)
    for pat in _PROMO_RES:
        m = re.search(pat, t)
        if m:
            w = m.group(1)
            promo = PROMO_WORD.get(w) or PROMO_LETTER.get(w)
            promo_span = m.span(1)
            break

    hits = [(m.start(), PIECE_WORD[m.group(1)]) for m in _PIECE_RE.finditer(t)
            if not (promo_span[0] <= m.start() < promo_span[1])]
    cap = _CAPTURE_RE.search(t)
    with_m = re.search(r"\bwith\s+(?:my\s+|the\s+|a\s+)?(pawn|knight|bishop|rook|queen|king)\b", t)
    victim = None
    if with_m:                                   # "take it with my bishop"
        mover = PIECE_WORD[with_m.group(1)]
        victim = next((p for (i, p) in hits if i < with_m.start()), None)
    elif cap and hits:                           # a piece named after "takes" is the victim
        before = [p for (i, p) in hits if i < cap.start()]
        mover = before[-1] if before else None
        victim = next((p for (i, p) in hits if i > cap.start()), None)
    else:
        mover = hits[0][1] if hits else None

    squares = [chess.parse_square(m.group(1) + m.group(2)) for m in _SQUARE_RE.finditer(t)]
    dm = _DEST_RE.search(t)
    if dm:
        dest = chess.parse_square(dm.group(1) + dm.group(2))
    else:
        dest = squares[-1] if squares else None  # "promote to a rook" names no square at all
    if dest is None and mover is None and promo is None and not cap:
        return None, []
    origin = next((s for s in squares if s != dest), None)
    # "e takes d5": a bare file before the verb is the pawn that captures.
    # "the e pawn takes d5": a file before "pawn" names it too. A bare "a"
    # is the article ("a pawn to d4"), so the a-file needs "the/my/your".
    fm = (re.search(r"\b([a-h])\s+(?:takes?|captures?|x)\b", t)
          or re.search(r"\b(?:pawn|knight|bishop|rook|queen|king)\s+([a-h])\b", t)
          or re.search(r"\b(?:the|my|your)\s+([a-h])\s*-?\s*pawn\b", t)
          or re.search(r"\b([b-h])\s*-?\s*pawn\b", t))
    origin_file = chess.FILE_NAMES.index(fm.group(1)) if fm else None
    rm = re.search(r"\b(?:pawn|knight|bishop|rook|queen|king)\s+([1-8])\b", t)
    origin_rank = int(rm.group(1)) - 1 if rm else None

    cands = []
    for mv in board.legal_moves:
        if dest is not None and mv.to_square != dest:
            continue
        if origin is not None and mv.from_square != origin:
            continue
        if origin_file is not None and chess.square_file(mv.from_square) != origin_file:
            continue
        if origin_rank is not None and chess.square_rank(mv.from_square) != origin_rank:
            continue
        if mover is not None and board.piece_at(mv.from_square).piece_type != mover:
            continue
        if cap and not board.is_capture(mv):
            continue
        if victim is not None:
            hit = board.piece_at(mv.to_square)
            if (chess.PAWN if board.is_en_passant(mv) else hit and hit.piece_type) != victim:
                continue
        if promo is not None and mv.promotion != promo:
            continue
        cands.append(mv)

    if len(cands) > 1 and len({(m.from_square, m.to_square) for m in cands}) == 1:
        cands = [m for m in cands if m.promotion in (None, chess.QUEEN)]   # promotion defaults to queen
    if len(cands) == 1:
        return cands[0], []
    return None, cands


def explain_illegal(board, text):
    """For a move that was understood but is not legal, what the named piece
    can actually do: 'the pawn on e3 can move to e4' beats a list of every
    legal move. Returns a sentence, or None when the words name no piece of
    the side to move."""
    t = fold_spoken_squares(" " + re.sub(r"[^a-z0-9=\s']", " ", str(text).lower()) + " ")
    pm = re.fullmatch(r"\s*p\s*([a-h][1-8])?\s*x?\s*([a-h][1-8])\s*", t)
    if pm:                                       # "pe3d4" / "pd4" squashed forms
        t = f" pawn {pm.group(1) or ''} to {pm.group(2)} "
    squares = [chess.parse_square(m.group(1) + m.group(2)) for m in _SQUARE_RE.finditer(t)]
    named = [PIECE_WORD[m.group(1)] for m in _PIECE_RE.finditer(t)]
    mover = named[0] if named else None
    own = [s for s in squares if (p := board.piece_at(s)) and p.color == board.turn]
    if own:
        sq = own[0]
        piece = chess.piece_name(board.piece_type_at(sq))
        dests = sorted({chess.square_name(m.to_square) for m in board.legal_moves if m.from_square == sq})
        if not dests:
            return f"The {piece} on {chess.square_name(sq)} has no legal moves right now."
        return f"The {piece} on {chess.square_name(sq)} can move to {', '.join(dests)}."
    if mover is not None and squares:
        dest = squares[-1]
        movers = sorted({chess.square_name(m.from_square) for m in board.legal_moves
                         if board.piece_type_at(m.from_square) == mover})
        piece = chess.piece_name(mover)
        if not movers:
            return f"None of your {piece}s can move right now."
        return (f"No {piece} can reach {chess.square_name(dest)} right now; "
                f"the {piece}s that can move are on {', '.join(movers)}.")
    return None


def parse_move(board, text):
    """Accept UCI (e2e4/e7e8q), SAN (Nf3, exd5, O-O), or spoken English.

    Returns (move, alternatives): a legal move, or None - with the candidates
    when the words fit more than one legal move, so the caller can ask which."""
    if not text:
        return None, []
    t = str(text).strip()[:120]
    nl = t.lower()
    # natural-language castling
    if "castle" in nl or nl in ("o-o", "oo", "0-0", "o-o-o", "ooo", "0-0-0"):
        want_long = ("queen" in nl) or ("long" in nl) or nl in ("o-o-o", "ooo", "0-0-0")
        for c in (("O-O-O",) if want_long else ("O-O",)):
            try:
                return board.parse_san(c), []
            except Exception:
                pass
    # UCI
    compact = nl.replace(" ", "").replace("-", "")
    try:
        mv = chess.Move.from_uci(compact)
        if mv in board.legal_moves:
            return mv, []
    except Exception:
        pass
    # An explicit pawn letter, which SAN omits but people and models write:
    # "Pd4", "pd4", "P-d4", "Pxd5", "Pe3xd4", "pe3d4".
    pm = re.fullmatch(r"[pP]\s*-?\s*([a-h][1-8])?\s*[-x]?\s*([a-h][1-8])\s*(=?\s*[qrbnQRBN])?[+#!?]*", t)
    if pm:
        frm, to = pm.group(1), pm.group(2)
        promo = (pm.group(3) or "").replace("=", "").strip().lower()
        try:
            if frm:
                mv = chess.Move.from_uci(frm + to + promo)
                if mv in board.legal_moves:
                    return mv, []
            else:
                cands = [m for m in board.legal_moves
                         if m.to_square == chess.parse_square(to)
                         and board.piece_type_at(m.from_square) == chess.PAWN
                         and (not promo or m.promotion == chess.Piece.from_symbol(promo).piece_type)
                         and (not ("x" in t.lower()) or board.is_capture(m))]
                if len(cands) > 1 and len({(m.from_square, m.to_square) for m in cands}) == 1:
                    cands = [m for m in cands if m.promotion in (None, chess.QUEEN)]
                if len(cands) == 1:
                    return cands[0], []
                if cands:
                    return None, cands
        except ValueError:
            pass
    # SAN, including the lower-cased piece letter a model often emits ("nf3").
    squashed = t.replace(" ", "")
    cands = [t, squashed, t.replace("takes", "x").replace(" ", "")]
    if len(squashed) > 2 and squashed[0] in "nbrqk":
        cands.append(squashed[0].upper() + squashed[1:])
    for cand in cands:
        try:
            return board.parse_san(cand), []
        except Exception:
            pass
    # spoken English ("knight from b1 to d2", "pawn takes d5", "promote to a rook")
    return resolve_spoken(board, t)


def material_balance(board):
    bal = 0
    for pt, val in PIECE_VALUE.items():
        bal += val * (len(board.pieces(pt, chess.WHITE)) - len(board.pieces(pt, chess.BLACK)))
    return bal  # positive => White ahead


def position_status(board):
    if board.is_checkmate():
        return "checkmate"
    if board.is_stalemate():
        return "stalemate"
    if board.is_insufficient_material():
        return "draw_insufficient"
    if board.can_claim_threefold_repetition():
        return "draw_repetition"
    if board.is_check():
        return "check"
    return "playing"


def describe_end(board):
    if board.is_checkmate():
        winner = "White" if board.turn == chess.BLACK else "Black"
        return f"Checkmate — {winner} wins."
    if board.is_stalemate():
        return "Stalemate — it's a draw."
    if board.is_insufficient_material():
        return "Draw — insufficient material."
    if board.can_claim_threefold_repetition():
        return "Draw by repetition."
    return "The game is over."


def board_of(st):
    return chess.Board(st["fen"])


def is_players_turn(st, board):
    return (board.turn == chess.WHITE) == (st["player_color"] == "white")


def apply_move(st, board, move, source, narrated):
    """Push a move, record SAN + captured piece on the game, and queue it for
    narration when Sigmond has not said it. Returns SAN."""
    san = board.san(move)
    mover_white = board.turn == chess.WHITE
    captured = None
    if board.is_en_passant(move):
        captured = "p" if mover_white else "P"
    elif board.is_capture(move):
        cp = board.piece_at(move.to_square)
        if cp:
            captured = cp.symbol()
    board.push(move)
    if captured:
        (st["captured_by_white"] if mover_white else st["captured_by_black"]).append(captured)
    st["history"].append(san)
    st["fen"] = board.fen()
    st["counts"][source] = st["counts"].get(source, 0) + 1
    if not narrated:
        store.queue_unnarrated(st, san, source)
    return san


def board_payload(st, board, last_move=None):
    """The UI board-update event payload (also every REST response body)."""
    over = board.is_game_over()
    gif = st.get("last_gif")
    payload = {
        "type": "board_update",
        "game_id": st["game_id"],
        "fen": board.fen(),
        "last_move": last_move.uci() if last_move else None,
        "gif_id": gif,
        "gif_url": f"/api/experiences/chess/gif/{gif}" if gif else None,
        "turn": "white" if board.turn == chess.WHITE else "black",
        "legal_moves": [m.uci() for m in board.legal_moves],
        "status": position_status(board),
        "in_check": board.is_check(),
        "game_over": over,
        "result": board.result() if over else None,
        "captured_by_white": list(st["captured_by_white"]),
        "captured_by_black": list(st["captured_by_black"]),
        "material": material_balance(board),
        "history": list(st["history"]),
        "player_color": st["player_color"],
        "player_name": st.get("player_name", ""),
        "difficulty": st["difficulty"],
        "mode": st.get("mode", "game"),
    }
    if st.get("resigned"):
        payload.update({"game_over": True, "status": "resigned", "result": st["result"]})
    return payload


def _finish_if_over(st, board):
    if board.is_game_over():
        st["game_over"] = True
        st["result"] = board.result()
        return True
    return False


def engine_opening(st, source_narrated):
    """If it is the engine's move (the player took Black, or an earlier engine
    reply failed), play it. Returns (san or None, move or None). Raises
    engine.EngineError and leaves the board untouched on failure."""
    board = board_of(st)
    if st.get("game_over") or board.is_game_over() or is_players_turn(st, board):
        return None, None
    fen_before = st["fen"]
    move = engine.engine_reply(board, st["difficulty"])
    san = apply_move(st, board, move, "engine", narrated=source_narrated)
    _finish_if_over(st, board)
    attach_gif(st, fen_before, [move.uci()])
    leaderboard.record(st)
    return san, move


def do_player_then_engine(st, move_text, source="voice"):
    """Core shared by voice (SWAIG) and board (REST): apply the human move,
    then the engine's reply. `source` is 'voice' or 'click'; voice moves are
    already being spoken by Sigmond, click moves are queued for
    check_board_moves. Returns (ok, message, payload)."""
    board = board_of(st)
    if st.get("game_over") or board.is_game_over():
        return False, "The game is already over. Start a new game to play again.", board_payload(st, board)

    if not is_players_turn(st, board):
        # The engine owes a move (an opening as Black whose engine call failed).
        try:
            engine_opening(st, source_narrated=(source == "voice"))
        except engine.EngineError:
            return False, ENGINE_TROUBLE, board_payload(st, board)
        board = board_of(st)
        if st.get("game_over"):
            return False, describe_end(board), board_payload(st, board)

    move, alts = parse_move(board, move_text)
    if move is not None and move not in board.legal_moves:
        move = None
    if move is None and alts:
        opts = ", ".join(spoken_move(board.san(m)) for m in alts[:4])
        return False, (f"'{move_text}' fits more than one move here: {opts}. Ask the player "
                       "which one they mean - do not pick for them, and do not start a new game."), board_payload(st, board)
    if move is None:
        why = explain_illegal(board, move_text)
        sample = ", ".join(board.san(m) for m in list(board.legal_moves)[:10])
        return False, (f"'{move_text}' isn't a legal move here. " + (why + " " if why else "")
                       + f"Legal options include: {sample}. The board is unchanged: tell the "
                       "player, and ask for a different move. Do not start a new game."), board_payload(st, board)

    # Work out the engine's reply on a copy first: if the engine fails, nothing
    # is applied and the player simply tries again.
    trial = board.copy()
    trial.push(move)
    emove = None
    if not trial.is_game_over():
        try:
            emove = engine.engine_reply(trial, st["difficulty"])
        except engine.EngineError:
            return False, ENGINE_TROUBLE, board_payload(st, board)

    fen_before = st["fen"]
    narrate = (source == "voice")
    ucis = [move.uci()]
    # Learn mode: grade the player's move so Sigmond can coach it. Stored on
    # the game so make_move (voice) or check_board_moves (click) delivers it.
    if st.get("mode") == "learn":
        st["pending_coach"] = coach_note(fen_before, move.uci())
    human_san = apply_move(st, board, move, source, narrated=narrate)
    msg = f"You played {spoken_move(human_san)}. "

    if _finish_if_over(st, board):
        attach_gif(st, fen_before, ucis)
        leaderboard.record(st)
        return True, msg + describe_end(board), board_payload(st, board, move)

    ucis.append(emove.uci())
    engine_san = apply_move(st, board, emove, "engine", narrated=narrate)
    msg += f"I play {spoken_move(engine_san)}."
    if board.is_check() and not board.is_game_over():
        msg += " Check!"
    if _finish_if_over(st, board):
        msg += " " + describe_end(board)
    attach_gif(st, fen_before, ucis)
    leaderboard.record(st)
    return True, msg, board_payload(st, board, emove)


def resign(st):
    st["game_over"] = True
    st["resigned"] = True
    st["result"] = "0-1" if st["player_color"] == "white" else "1-0"
    leaderboard.record(st)
    return board_payload(st, board_of(st))


def set_difficulty(st, level):
    """Upstream's change_difficulty logic. Returns the level set, or None."""
    lvl = str(level or "").strip().lower()
    cur = st.get("difficulty", "medium")
    if cur not in engine.DIFFICULTY_ORDER:
        cur = "medium"
    if lvl in ("harder", "stronger", "up"):
        lvl = engine.DIFFICULTY_ORDER[min(len(engine.DIFFICULTY_ORDER) - 1,
                                          engine.DIFFICULTY_ORDER.index(cur) + 1)]
    elif lvl in ("easier", "weaker", "down"):
        lvl = engine.DIFFICULTY_ORDER[max(0, engine.DIFFICULTY_ORDER.index(cur) - 1)]
    if lvl not in engine.DIFFICULTY:
        return None
    st["difficulty"] = lvl
    return lvl


def explain(term):
    term = str(term or "").strip().lower()
    if term:
        for key, val in CHESS_GLOSSARY.items():
            if key in term or term in key:
                return f"{key.title()}: {val}. Now, back to the game."
    return ("I'm not sure of that exact term, but ask me about castling, en passant, "
            "check, pins, forks, or promotion.")
