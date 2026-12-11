"""Chess port (signalwire-demos/chess @ c36cd07).

Pins what matters on a public, multi-visitor box: the agent renders and
registers upstream's nine tools; spoken moves resolve against the legal move
list (upstream's latest commit) and ambiguity is asked about, not guessed;
games are per visitor and bounded; the leaderboard lives in tryit's database
with upstream's scoring and validated names; Stockfish is found in the right
order, bounded, and a failure is a spoken error; GIFs render even with only
Pillow's default font; the page follows the shared browser contract; and
Sigmond's voice is chosen per call with nothing stored.

No test needs a Stockfish binary: the engine is mocked, and the one real-engine
check skips when none is installed.
"""
import json
import re
import shutil
import threading
from pathlib import Path

import chess
import pytest

import db as dbmod
from experiences.chess.engine import engine_reply as REAL_ENGINE_REPLY

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "web" / "apps" / "chess"

EXPECTED_TOOLS = {"make_move", "check_board_moves", "new_game", "change_difficulty",
                  "resign", "get_board", "explain_term", "hint", "end_call"}

SDK_TAG = ('<script src="https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js" '
           'integrity="sha384-R8RdFKLlJyUIOdefTJ/T6O7+QgBKhRkvB6bHJeYyBl64BZH4IyLkiezGj1Qf2GBz" '
           'crossorigin="anonymous"></script>')
BRIDGE_TAG = '<script src="/apps/_bridge.js"></script>'


def _first_legal(board, level):
    """Deterministic stand-in for Stockfish."""
    return sorted(board.legal_moves, key=lambda m: m.uci())[0]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from experiences.chess import engine, gifs, state as store
    store.clear()
    gifs.clear()
    monkeypatch.setattr(engine, "engine_reply", _first_legal)
    yield store
    store.clear()
    gifs.clear()


@pytest.fixture
def agent(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/chess.db")
    from experiences.chess.agent import ChessAgent
    return ChessAgent()


def _tool(agent, name, args, call_id, global_data=None):
    fn = agent._tool_registry.get_all_functions()[name]
    return fn.handler(args, {"call_id": call_id, "global_data": global_data or {}})


def _events(result):
    return [v["user_event"]["event"]
            for act in result.to_dict().get("action", []) if "SWML" in act
            for v in act["SWML"]["sections"]["main"] if "user_event" in v]


def _board_event(result):
    return next(e for e in _events(result) if e.get("type") == "board_update")


# ── agent ─────────────────────────────────────────────────────────────────

def test_identity_route_and_cap(agent):
    assert agent.get_name() == "chess"
    assert agent.route == "/agents/chess"
    assert "max_duration" in agent._render_swml()


def test_swml_renders_with_the_nine_tools(agent):
    doc = json.loads(agent._render_swml())
    main = doc["sections"]["main"]
    ai = next(v["ai"] for v in main if "ai" in v)
    assert {f["function"] for f in ai["SWAIG"]["functions"]} >= EXPECTED_TOOLS
    assert set(agent._tool_registry.get_all_functions()) == EXPECTED_TOOLS
    assert ai["params"]["functions_on_speaker_timeout"] is True
    assert ai["params"]["video_idle_file"].endswith(".mp4")
    assert "SignalWire context" in json.dumps(ai["prompt"])
    # The showcase does not record calls (upstream recorded to MP3).
    assert not any("record_call" in v for v in main)


def test_call_row_experience_is_chess(agent):
    from models import Call
    agent.record_call_start({"call": {"call_id": "chess-row-1"}, "vars": {}})
    s = dbmod.SessionLocal()
    try:
        assert s.query(Call).filter_by(call_id="chess-row-1").one().experience == "chess"
    finally:
        s.close()


def test_registry_entry():
    from experiences.registry import get, rail_groups
    e = get("chess")
    assert e["group"] == "Video avatars" and e["video"] is True
    assert e["live"] is True and e["hosted_ui"] is True
    assert e["route"] == "/agents/chess"
    assert e["tool_count"] == len(EXPECTED_TOOLS)
    assert e["source_repo"] == "https://github.com/signalwire-demos/chess"
    assert e["external_url"] == "https://chess.signalwire.io"
    keys = [i["key"] for g in rail_groups() if g["group"] == "Video avatars" for i in g["items"]]
    assert keys.index("chess") == keys.index("blackjack") + 1


# ── spoken-move resolution (upstream c36cd07) ─────────────────────────────

def _parse(fen, text):
    from experiences.chess.game import parse_move
    return parse_move(chess.Board(fen), text)


START = chess.STARTING_FEN
# 1.d4 and a knight on f3: both knights reach d2.
TWO_KNIGHTS = "rnbqkbnr/pppppppp/8/8/3P4/5N2/PPP1PPPP/RNBQKB1R w KQkq - 1 2"
AFTER_E4_D5 = "rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq d6 0 2"
PROMOTE = "8/P7/8/8/8/8/8/k6K w - - 0 1"


@pytest.mark.parametrize("fen,text,uci", [
    (START, "pawn to e4", "e2e4"),
    (START, "knight to f3", "g1f3"),
    (START, "e2 e4", "e2e4"),
    (START, "Nf3", "g1f3"),
    (START, "nf3", "g1f3"),
    (START, "g1f3", "g1f3"),
    (START, "king's pawn to e4", "e2e4"),
    (TWO_KNIGHTS, "knight on b1 to d2", "b1d2"),
    (TWO_KNIGHTS, "knight from f3 to d2", "f3d2"),
    (AFTER_E4_D5, "pawn takes d5", "e4d5"),
    (AFTER_E4_D5, "e takes d5", "e4d5"),
    (PROMOTE, "promote to a rook", "a7a8r"),
    (PROMOTE, "pawn to a8", "a7a8q"),     # promotion defaults to a queen
])
def test_spoken_moves_resolve_against_legal_moves(fen, text, uci):
    move, alts = _parse(fen, text)
    assert move is not None and move.uci() == uci, (text, alts)


def test_a_phrase_that_fits_two_moves_is_returned_to_ask_about():
    move, alts = _parse(TWO_KNIGHTS, "knight to d2")
    assert move is None
    assert {m.uci() for m in alts} == {"b1d2", "f3d2"}


def test_ambiguous_voice_move_asks_instead_of_playing(agent):
    from experiences.chess import state as store
    gid = store.create()
    with store.locked(gid) as st:
        st["fen"] = TWO_KNIGHTS
    r = _tool(agent, "make_move", {"move": "knight to d2"}, "c-amb", {"game_id": gid})
    assert "fits more than one move" in r.response and "knight b to d2" in r.response
    with store.locked(gid) as st:
        assert st["history"] == [] and st["fen"] == TWO_KNIGHTS


def test_illegal_move_lists_legal_options(agent):
    r = _tool(agent, "make_move", {"move": "queen to h5"}, "c-illegal")
    assert "isn't a legal move" in r.response and "Legal options include" in r.response


@pytest.mark.parametrize("san,spoken", [
    ("Nc4", "knight to c4"), ("exd5", "e takes d5"), ("Bxf7+", "bishop takes f7, check"),
    ("O-O", "castle kingside"), ("O-O-O", "castle queenside"),
    ("e8=Q", "pawn to e8 promoting to queen"), ("Qh5#", "queen to h5, checkmate"),
])
def test_moves_are_spoken_naturally(san, spoken):
    from experiences.chess.game import spoken_move
    assert spoken_move(san) == spoken


def test_voice_move_plays_and_engine_replies(agent):
    r = _tool(agent, "make_move", {"move": "pawn to e4"}, "c-play")
    assert r.response.startswith("You played pawn to e4. I play ")
    ev = _board_event(r)
    assert ev["history"][0] == "e4" and len(ev["history"]) == 2
    assert ev["gif_url"] == f"/api/experiences/chess/gif/{ev['gif_id']}"


def test_tools_explain_difficulty_and_resign(agent):
    assert "Castle:" in _tool(agent, "explain_term", {"term": "castle"}, "c-x").response
    assert "not sure" in _tool(agent, "explain_term", {"term": ""}, "c-x").response
    assert "set to hard" in _tool(agent, "change_difficulty", {"level": "harder"}, "c-x").response
    assert "set to master" in _tool(agent, "change_difficulty", {"level": "master"}, "c-x").response
    assert "these levels" in _tool(agent, "change_difficulty", {"level": "grandmaster"}, "c-x").response
    r = _tool(agent, "resign", {}, "c-x")
    ev = _board_event(r)
    assert ev["status"] == "resigned" and ev["result"] == "0-1" and ev["game_over"] is True


def test_end_call_hangs_up(agent):
    r = _tool(agent, "end_call", {}, "c-end")
    acts = json.dumps(r.to_dict())
    assert "hangup" in acts and "call_ended" in acts


def test_clicked_moves_are_narrated_once(client, agent):
    from experiences.chess import state as store
    gid = client.post("/api/experiences/chess/new").json()["game_id"]
    store.bind_call("c-click", gid)
    assert client.post("/api/experiences/chess/move",
                       params={"game_id": gid, "move": "e2e4"}).json()["ok"]
    first = _tool(agent, "check_board_moves", {}, "c-click", {"game_id": gid})
    assert "The USER moved pawn to e4" in first.response and "already replied" in first.response
    again = _tool(agent, "check_board_moves", {}, "c-click", {"game_id": gid})
    assert again.response.startswith("No new board moves")


# ── per-visitor games ─────────────────────────────────────────────────────

def test_two_calls_never_share_a_board(agent):
    from experiences.chess import state as store
    a, b = store.create(), store.create()
    _tool(agent, "make_move", {"move": "e4"}, "call-a", {"game_id": a})
    _tool(agent, "make_move", {"move": "d4"}, "call-b", {"game_id": b})
    with store.locked(a) as sa:
        assert sa["history"][0] == "e4"
    with store.locked(b) as sb:
        assert sb["history"][0] == "d4"


def test_a_call_without_a_game_gets_its_own_not_the_latest(agent):
    from experiences.chess import state as store
    other = store.create()
    _tool(agent, "make_move", {"move": "e4"}, "call-other", {"game_id": other})
    # A brand-new call that names no game must not land on the newest one.
    r = _tool(agent, "get_board", {}, "call-fresh")
    assert "no moves yet" in r.response
    mine = store.game_for_call("call-fresh")
    assert mine and mine != other
    # A forged or unknown id is ignored the same way.
    r = _tool(agent, "get_board", {}, "call-forged", {"game_id": "f" * 32})
    assert "no moves yet" in r.response and store.game_for_call("call-forged") not in (None, other)


def test_swml_request_binds_the_call_to_the_dialled_game(client):
    from experiences.chess import state as store
    gid = client.post("/api/experiences/chess/new").json()["game_id"]
    doc = _swml(client, {"game_id": gid, "player_name": "Ada", "mode": "learn"}, "call-bind")
    gd = next(v["ai"] for v in doc["sections"]["main"] if "ai" in v)["global_data"]
    assert gd["game_id"] == gid and gd["player_name"] == "Ada" and gd["mode"] == "learn"
    assert store.game_for_call("call-bind") == gid
    # The next call (another visitor) inherits none of it.
    gd2 = next(v["ai"] for v in _swml(client, {}, "call-other")["sections"]["main"]
               if "ai" in v)["global_data"]
    assert "game_id" not in gd2 and "player_name" not in gd2
    # Unknown ids and invalid names never reach global_data.
    gd3 = next(v["ai"] for v in _swml(client, {"game_id": "../x", "player_name": "<b>x</b>"},
                                        "call-bad")["sections"]["main"] if "ai" in v)["global_data"]
    assert "game_id" not in gd3 and "player_name" not in gd3


def test_games_are_evicted_and_memory_is_bounded(fresh, monkeypatch):
    store = fresh
    monkeypatch.setattr(store, "MAX_GAMES", 3)
    ids = [store.create(call_id=f"call-{i}") for i in range(6)]
    assert set(store._games) == set(ids[-3:])
    assert set(store._calls.values()) <= set(store._games)
    # Touching a game keeps it; idle past the TTL drops it and its call binding.
    for st in store._games.values():
        st["ts"] -= store.TTL + 1
    assert not store.exists(ids[-1])
    assert store._games == {} and store._calls == {}


def test_reading_never_creates_a_game(client, fresh):
    for gid in ("0" * 32, "nope", ""):
        assert client.get("/api/experiences/chess/state", params={"game_id": gid}).status_code == 404
        assert client.post("/api/experiences/chess/move",
                           params={"game_id": gid, "move": "e2e4"}).status_code in (404, 422)
    assert fresh._games == {}


# ── REST ──────────────────────────────────────────────────────────────────

def test_rest_new_move_state_and_restart_in_place(client):
    j = client.post("/api/experiences/chess/new",
                    params={"difficulty": "easy", "player_color": "white"}).json()
    gid = j["game_id"]
    assert re.fullmatch(r"[0-9a-f]{32}", gid) and j["board"]["game_id"] == gid
    assert "e2e4" in j["board"]["legal_moves"]
    r = client.post("/api/experiences/chess/move", params={"game_id": gid, "move": "e2e4"}).json()
    assert r["ok"] and r["board"]["history"][0] == "e4" and len(r["board"]["history"]) == 2
    bad = client.post("/api/experiences/chess/move", params={"game_id": gid, "move": "e1e8"}).json()
    assert bad["ok"] is False and "isn't a legal move" in bad["message"]
    assert client.get("/api/experiences/chess/state",
                      params={"game_id": gid}).json()["board"]["history"][0] == "e4"
    # New game under the same id (the page's New game during a call).
    again = client.post("/api/experiences/chess/new", params={"game_id": gid}).json()
    assert again["game_id"] == gid and again["board"]["history"] == []


def test_rest_new_as_black_lets_the_engine_open(client):
    j = client.post("/api/experiences/chess/new", params={"player_color": "black"}).json()
    assert len(j["board"]["history"]) == 1 and j["board"]["turn"] == "black"


def test_click_is_pushed_to_the_bound_call_only(client, monkeypatch):
    from experiences.chess import nudge, state as store
    pushed = []
    monkeypatch.setattr(nudge, "push_async", lambda *a: pushed.append(a))
    gid = client.post("/api/experiences/chess/new").json()["game_id"]
    client.post("/api/experiences/chess/move", params={"game_id": gid, "move": "e2e4"})
    assert pushed == []                       # no call bound yet
    store.bind_call("call-live", gid)
    client.post("/api/experiences/chess/move", params={"game_id": gid, "move": "d2d4"})
    assert len(pushed) == 1
    _creds, g, call_id, user_san, agent_san = pushed[0]
    assert g == gid and call_id == "call-live" and user_san == "d4" and agent_san


def test_engine_backed_routes_are_rate_limited(client, monkeypatch):
    import ratelimit
    monkeypatch.setattr(ratelimit, "CHESS_IP_LIMIT", 2)
    if hasattr(client.app.state, "rate_limiters"):
        delattr(client.app.state, "rate_limiters")
    assert client.post("/api/experiences/chess/new").status_code == 200
    assert client.post("/api/experiences/chess/new").status_code == 200
    assert client.post("/api/experiences/chess/new").status_code == 429


# ── leaderboard ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,clean", [
    ("Ada", "Ada"), ("  Ada   Lovelace ", "Ada Lovelace"), ("O'Brien-Smith_2.", "O'Brien-Smith_2."),
    ("Zoë", "Zoë"), ("李雷", "李雷"), ("", ""), (None, ""),
    ("<script>", None), ("a&b", None), ('x"y', None), ("x" * 33, None),
    ("tab\there", "tab here"), ("nul\x00", None), ("♞", None),
])
def test_player_names_are_validated(raw, clean):
    from experiences.chess.leaderboard import clean_name
    assert clean_name(raw) == clean


def test_game_points_match_upstream():
    from experiences.chess.leaderboard import game_points
    assert game_points("medium", 20, "win") == 5 + 30 + 6
    assert game_points("master", 10, "win") == 5 + 80 + 32
    assert game_points("hard", 50, "draw") == 5 + 15
    assert game_points("easy", 30, "loss") == 5


def test_leaderboard_round_trip_on_the_database(client):
    from experiences.chess import leaderboard, state as store

    def finished(name, color, result, difficulty, plies):
        gid = store.create(difficulty, color, name)
        with store.locked(gid) as st:
            st["history"] = ["e4"] * plies
            st["result"] = result
            st["game_over"] = True
            leaderboard.record(st)

    finished("Ada", "white", "1-0", "medium", 20)      # win  41
    finished("Ada", "black", "1-0", "easy", 30)        # loss  5
    finished("Bob", "white", "1/2-1/2", "hard", 50)    # draw 20
    finished("", "white", "0-1", "master", 40)         # guest loss: Sigmond only
    body = client.get("/api/experiences/chess/leaderboard").json()
    players = {p["name"]: p for p in body["players"]}
    assert set(players) == {"Ada", "Bob"}
    assert players["Ada"]["points"] == 46.0 and players["Ada"]["wins"] == 1
    assert players["Ada"]["losses"] == 1 and players["Ada"]["best_win"] == "medium"
    assert players["Ada"]["rank"] == 1 and players["Bob"]["rank"] == 2
    sig = body["sigmond"]
    assert (sig["games"], sig["wins"], sig["losses"], sig["draws"]) == (4, 2, 1, 1)
    stats = client.get("/api/experiences/chess/stats").json()
    assert stats["games"] == 4 and stats["results"]["1-0"] == 2


def test_a_page_load_writes_no_leaderboard_row(client):
    from models import ChessGame
    client.post("/api/experiences/chess/new", params={"player_name": "Ada"})
    s = dbmod.SessionLocal()
    try:
        assert s.query(ChessGame).count() == 0
    finally:
        s.close()


def test_rename_validates_and_attributes(client):
    gid = client.post("/api/experiences/chess/new").json()["game_id"]
    r = client.post("/api/experiences/chess/rename", params={"game_id": gid, "player_name": "<img src=x>"})
    assert r.status_code == 400
    assert client.post("/api/experiences/chess/new", params={"player_name": "<b>"}).status_code == 400
    ok = client.post("/api/experiences/chess/rename", params={"game_id": gid, "player_name": "Grace"})
    assert ok.json() == {"ok": True, "player_name": "Grace"}
    client.post("/api/experiences/chess/move", params={"game_id": gid, "move": "e2e4"})
    client.post("/api/experiences/chess/resign", params={"game_id": gid})
    names = [p["name"] for p in client.get("/api/experiences/chess/leaderboard").json()["players"]]
    assert names == ["Grace"]


def test_leaderboard_page_escapes_names():
    html = (APP_DIR / "leaderboard.html").read_text()
    assert "/api/experiences/chess/leaderboard" in html and "'/chess/leaderboard'" not in html
    assert "${esc(p.name)}" in html
    assert "${p.name}" not in html
    assert "const initial = n => esc(" in html


# ── engine ────────────────────────────────────────────────────────────────

def test_engine_path_resolution_order(monkeypatch):
    from experiences.chess import engine
    present = set()
    monkeypatch.setattr(engine.os.path, "isfile", lambda p: p in present)
    monkeypatch.setattr(engine.os, "access", lambda p, mode: p in present)
    monkeypatch.setattr(engine.shutil, "which", lambda name: None)
    monkeypatch.delenv("STOCKFISH_PATH", raising=False)
    assert engine.stockfish_path() is None
    present.add("/usr/games/stockfish")
    assert engine.stockfish_path() == "/usr/games/stockfish"
    present.add("/app/.apt/usr/games/stockfish")
    assert engine.stockfish_path() == "/app/.apt/usr/games/stockfish"
    monkeypatch.setattr(engine.shutil, "which", lambda name: "/opt/bin/stockfish")
    assert engine.stockfish_path() == "/opt/bin/stockfish"
    monkeypatch.setenv("STOCKFISH_PATH", "/custom/stockfish")
    assert engine.stockfish_path() == "/custom/stockfish"


class _FakeEngine:
    def __init__(self, log, fail=False):
        self.log, self.fail = log, fail

    def configure(self, opts):
        self.log.setdefault("configure", []).append(dict(opts))

    def play(self, board, limit):
        self.log["limit"] = limit
        if self.fail:
            raise chess.engine.EngineTerminatedError("boom")
        return chess.engine.PlayResult(sorted(board.legal_moves, key=lambda m: m.uci())[0], None)

    def quit(self):
        self.log["quit"] = True


@pytest.fixture
def real_engine_reply(monkeypatch):
    """Undo the autouse mock so engine_reply itself runs (against a fake process)."""
    from experiences.chess import engine
    monkeypatch.setattr(engine, "engine_reply", REAL_ENGINE_REPLY)
    monkeypatch.setattr(engine, "stockfish_path", lambda: "/fake/stockfish")
    return engine


def test_engine_calls_are_bounded(real_engine_reply, monkeypatch):
    engine = real_engine_reply
    log = {}

    def popen(path, **kw):
        log["path"], log["kw"] = path, kw
        return _FakeEngine(log)

    monkeypatch.setattr(engine.chess.engine.SimpleEngine, "popen_uci", staticmethod(popen))
    move = engine.engine_reply(chess.Board(), "master")
    assert move in chess.Board().legal_moves
    assert log["path"] == "/fake/stockfish"
    assert log["kw"]["timeout"] == engine.COMMAND_TIMEOUT <= 10
    assert {"Threads": 1, "Hash": 16} in log["configure"]
    assert {"Skill Level": 20} in log["configure"]
    assert 0 < log["limit"].time <= engine.MAX_MOVE_SECONDS <= 5
    assert log["quit"] is True
    # Every level stays under the ceiling, and upstream's ladder is kept.
    assert engine.DIFFICULTY_ORDER == ["beginner", "easy", "medium", "hard", "master"]
    assert all(engine.think_time(lvl) <= engine.MAX_MOVE_SECONDS for lvl in engine.DIFFICULTY)
    assert engine.ANALYSIS_TIME <= engine.MAX_ANALYSIS_SECONDS


def test_engine_concurrency_is_capped(real_engine_reply, monkeypatch):
    engine = real_engine_reply
    monkeypatch.setattr(engine, "SLOT_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(engine, "_slots", threading.BoundedSemaphore(1))
    monkeypatch.setattr(engine.chess.engine.SimpleEngine, "popen_uci",
                        staticmethod(lambda p, **kw: _FakeEngine({})))
    assert engine._slots.acquire(timeout=0.1)       # someone else is thinking
    try:
        with pytest.raises(engine.EngineError):
            engine.engine_reply(chess.Board(), "easy")
    finally:
        engine._slots.release()
    assert engine.engine_reply(chess.Board(), "easy")  # slot free again


def test_engine_failures_raise_engine_error(real_engine_reply, monkeypatch):
    engine = real_engine_reply
    monkeypatch.setattr(engine.chess.engine.SimpleEngine, "popen_uci",
                        staticmethod(lambda p, **kw: _FakeEngine({}, fail=True)))
    with pytest.raises(engine.EngineError):
        engine.engine_reply(chess.Board(), "medium")
    monkeypatch.setattr(engine, "stockfish_path", lambda: None)
    with pytest.raises(engine.EngineError):
        engine.engine_reply(chess.Board(), "medium")
    # The best-effort helpers degrade instead of raising.
    assert engine.best_moves(chess.STARTING_FEN) == []
    assert engine.position_eval(chess.STARTING_FEN) is None
    assert engine.analyze_move(chess.STARTING_FEN, "e2e4") is None


def test_engine_failure_is_a_spoken_error_and_the_board_is_unchanged(agent, monkeypatch, client):
    from experiences.chess import engine, state as store

    def broken(board, level):
        raise engine.EngineError("stockfish not found")

    monkeypatch.setattr(engine, "engine_reply", broken)
    gid = store.create()
    r = _tool(agent, "make_move", {"move": "e4"}, "c-broken", {"game_id": gid})
    assert "engine didn't answer" in r.response and "nothing was played" in r.response
    assert _board_event(r)["history"] == []
    # Black's opening, the hint and the REST path fail the same way: spoken, not raised.
    r = _tool(agent, "new_game", {"player_color": "black"}, "c-broken", {"game_id": gid})
    assert "engine didn't answer" in r.response
    r = _tool(agent, "make_move", {"move": "e5"}, "c-broken", {"game_id": gid})
    assert "engine didn't answer" in r.response
    gid2 = client.post("/api/experiences/chess/new").json()["game_id"]
    j = client.post("/api/experiences/chess/move", params={"game_id": gid2, "move": "e2e4"}).json()
    assert j["ok"] is False and "engine didn't answer" in j["message"] and j["board"]["history"] == []


def test_hint_without_an_engine_is_spoken(agent, monkeypatch):
    from experiences.chess import engine
    monkeypatch.setattr(engine, "best_moves", lambda fen, n=3: [])
    assert "couldn't look at the board" in _tool(agent, "hint", {}, "c-hint").response
    monkeypatch.setattr(engine, "best_moves", lambda fen, n=3: [("e4", 30), ("d4", 25)])
    assert "pawn to e4" in _tool(agent, "hint", {}, "c-hint").response


@pytest.mark.skipif(shutil.which("stockfish") is None, reason="no local Stockfish binary")
def test_real_stockfish_plays_a_legal_move(real_engine_reply, monkeypatch):
    engine = real_engine_reply
    monkeypatch.setattr(engine, "stockfish_path", lambda: shutil.which("stockfish"))
    board = chess.Board()
    assert engine.engine_reply(board, "beginner") in board.legal_moves


# ── move GIFs ─────────────────────────────────────────────────────────────

def test_gif_route_renders_with_pillows_default_font(client, monkeypatch):
    from experiences.chess import chessgif
    monkeypatch.setattr(chessgif, "font_candidates", lambda: ["", "/nonexistent/font.ttf"])
    monkeypatch.setattr(chessgif, "_font", None)
    font, glyphs, source = chessgif.resolve_font()
    assert source == "pillow-default" and glyphs is chessgif.LETTERS
    gid = client.post("/api/experiences/chess/new").json()["game_id"]
    board = client.post("/api/experiences/chess/move",
                        params={"game_id": gid, "move": "e2e4"}).json()["board"]
    r = client.get(board["gif_url"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/gif"
    assert r.content[:4] == b"GIF8"
    assert client.get(board["gif_url"]).content == r.content   # cached
    assert client.get("/api/experiences/chess/gif/" + "0" * 24).status_code == 404
    assert client.get("/api/experiences/chess/gif/..%2f..%2fetc").status_code == 404


def test_font_resolution_order(monkeypatch, tmp_path):
    from experiences.chess import chessgif
    monkeypatch.delenv("CHESS_FONT", raising=False)
    assert chessgif.font_candidates()[1:] == [chessgif.APT_DEJAVU, chessgif.SYSTEM_DEJAVU,
                                              chessgif.FREESERIF]
    monkeypatch.setenv("CHESS_FONT", "/x/y.ttf")
    assert chessgif.font_candidates()[0] == "/x/y.ttf"
    assert chessgif.APT_DEJAVU == "/app/.apt/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def test_gif_caches_are_bounded(monkeypatch):
    from experiences.chess import gifs
    monkeypatch.setattr(gifs, "JOB_CAP", 3)
    st = {"player_color": "white"}
    for _ in range(6):
        gifs.attach_gif(st, chess.STARTING_FEN, ["e2e4"])
    assert len(gifs._jobs) == 3 and st["last_gif"] in gifs._jobs


# ── hosted page ───────────────────────────────────────────────────────────

def test_page_loads_exactly_the_shared_tags_in_order():
    html = (APP_DIR / "index.html").read_text()
    scripts = re.findall(r"<script\b[^>]*\bsrc=[^>]*>\s*</script>", html)
    assert scripts == [SDK_TAG, BRIDGE_TAG, '<script src="app.js"></script>']
    assert html.count("@signalwire/js") == 1
    assert not list(APP_DIR.glob("signalwire*.js"))
    for page in ("leaderboard.html", "how-it-works.html"):
        other = (APP_DIR / page).read_text()
        assert "signalwire-4" not in other and "@signalwire/js@" not in other


def test_page_uses_the_tryit_endpoints_and_v4_contract():
    js = (APP_DIR / "app.js").read_text()
    assert "fetch('/api/token/chess')" in js
    assert "const API = '/api/experiences/chess';" in js
    assert "/get_token" not in js and "'/chess/" not in js and "`/chess/" not in js
    assert "new SW.SignalWire(new SW.StaticCredentialProvider({ token: td.token }))" in js
    assert "isConnected$" in js and "status$" in js and "remoteStream$" in js
    assert "client.dial(td.address, {" in js
    assert "autoGainControl: false" in js
    assert "video: false" in js and "receiveVideo: true" in js
    assert "subscribe('user_event')" in js
    assert "game_id: gameId" in js
    for banned in ("rootElement", "setInputVolume", "sessionStorage", "authenticate:",
                   "getUserMedia", "/api/version", "recordToggle"):
        assert banned not in js, banned


def test_page_keeps_the_theme_toggle_and_escapes_agent_text():
    html = (APP_DIR / "index.html").read_text()
    js = (APP_DIR / "app.js").read_text()
    assert "localStorage.getItem('chessTheme')" in html and 'id="themeBtn"' in html
    assert "localStorage.setItem('chessTheme'" in js
    # Everything that reaches innerHTML from the server or the log is escaped.
    assert "${escapeHtml(msg)}" in js and "escapeHtml(w)" in js
    assert "nameLabel.textContent" in js and "bannerEl.textContent" in js


def test_page_has_no_deploy_footer_or_tunnel_bits():
    html = (APP_DIR / "index.html").read_text()
    for needle in ("github.com", "/api/version", "buildFooter", "trycloudflare", "recordToggle",
                   "?v="):
        assert needle not in html, needle
    for name in ("entrypoint.sh", "docker-compose.yml", "Dockerfile"):
        assert not (APP_DIR / name).exists()
    assert 'href="leaderboard.html"' in html and 'href="how-it-works.html"' in html


def test_pages_are_served_and_experience_redirects(client):
    for path in ("", "app.js", "leaderboard.html", "how-it-works.html",
                 "elevenlabs_voices.json", "inworld_voices.json", "chess-pieces.woff"):
        assert client.get("/apps/chess/" + path).status_code == 200, path
    r = client.get("/experiences/chess", follow_redirects=False)
    assert r.headers["location"] == "/apps/chess/"
    assert client.get("/api/token/chess").status_code != 404


# ── per-call voice ────────────────────────────────────────────────────────

def _swml(client, user_vars, call_id="chess-voice"):
    agent = client.app.state.agents["chess"]
    body = {"call": {"call_id": call_id}}
    if user_vars:
        body["vars"] = {"userVariables": dict(user_vars, interface="chess-web")}
    r = client.post(agent.route, json=body, auth=agent.get_basic_auth_credentials())
    assert r.status_code == 200, r.text
    return r.json()


def _languages(doc):
    return next(v["ai"]["languages"] for v in doc["sections"]["main"] if "ai" in v)


def test_picked_voice_is_spoken_and_nothing_persists(client):
    blob = json.dumps(_languages(_swml(client, {"voice": "elevenlabs.rachel"}, "v-a")))
    assert "rachel" in blob and "adam" not in blob
    blob = json.dumps(_languages(_swml(client, {"voice": "inworld.Ashley:inworld-tts-1.5-max"}, "v-b")))
    assert "Ashley" in blob and "inworld" in blob and "adam" not in blob
    # Unknown, forged or missing: the default.
    for uv in ({"voice": "evil.voice\"; drop"}, {"voice": "speechify.beatrice"}, {}):
        langs = _languages(_swml(client, uv, "v-c"))
        assert len(langs) == 1 and "adam" in json.dumps(langs)
    agent = client.app.state.agents["chess"]
    assert "rachel" not in json.dumps(agent._languages)


def test_every_offered_voice_is_allowed_and_sent_on_the_dial():
    from experiences.chess.agent import ALLOWED_VOICES, DEFAULT_VOICE
    js = (APP_DIR / "app.js").read_text()
    offered = set()
    for path in APP_DIR.glob("*_voices.json"):
        offered.update(v["voiceId"] for v in json.loads(path.read_text()))
    assert offered and offered <= ALLOWED_VOICES
    assert DEFAULT_VOICE == "elevenlabs.adam" in offered
    for name in re.findall(r"file: '([^']+)'", js):
        assert not name.startswith("/") and (APP_DIR / name).is_file(), name
    assert "voice: selectedVoice || DEFAULT_VOICE_ID" in js
    assert "const DEFAULT_VOICE_ID = 'elevenlabs.adam'" in js
    assert "localStorage.setItem('chessVoice'" in js and "?voice=" not in js


def test_agent_keeps_no_server_side_voice_store():
    src = (ROOT / "experiences" / "chess" / "agent.py").read_text()
    for marker in ("_selected_voice", "set_selected_voice", "_record_audio", "sqlite"):
        assert marker not in src, marker


# -- Side-by-side pawns and the many ways a square gets said ------------------
# Reported live: with pawns on d3 and e3, "pawn d4" came back illegal. The
# model passes the player's words on as SAN with an explicit pawn letter
# ("Pd4"), which plain SAN parsing rejects, and speech recognition writes
# squares as "d four", "dee four" or "delta 4".

import chess as _chess
from experiences.chess.game import parse_move as _resolve_move, explain_illegal as _why_illegal

_D3E3 = "rnbqkbnr/pppp1ppp/8/4p3/8/3PP3/PPP2PPP/RNBQKBNR w KQkq - 0 3"
_TAKE_D4 = "rnbqkb1r/pppppppp/8/8/3n4/2PPP3/PP3PPP/RNBQKBNR w KQkq - 1 4"   # c3/e3 can both take


@pytest.mark.parametrize("said", [
    "pawn d4", "Pawn D4.", "pawn to d4", "Pd4", "pd4", "P d4", "P-d4", "Pd3d4", "d3d4",
    "pawn d 4", "pawn d four", "pawn to d four", "pawn dee four", "pawn to delta 4",
    "pawn d for", "d four", "the d pawn to d4", "a pawn to d4", "push the pawn to d4",
])
def test_pawn_to_d4_with_a_neighbour_on_e3(said):
    board = _chess.Board(_D3E3)
    move, alts = _resolve_move(board, said)
    assert move is not None and board.san(move) == "d4", (said, alts)


@pytest.mark.parametrize("said,expected", [
    ("c takes d4", "cxd4"), ("pawn e3 takes d4", "exd4"), ("exd4", "exd4"),
    ("the e pawn takes d4", "exd4"), ("my e-pawn takes d4", "exd4"), ("c pawn takes d4", "cxd4"),
])
def test_naming_the_pawn_picks_the_capture(said, expected):
    board = _chess.Board(_TAKE_D4)
    move, _ = _resolve_move(board, said)
    assert move is not None and board.san(move) == expected


@pytest.mark.parametrize("said", ["pawn takes d4", "Pxd4", "pawn d4"])
def test_two_pawns_that_can_take_is_a_question_not_a_guess(said):
    board = _chess.Board(_TAKE_D4)
    move, alts = _resolve_move(board, said)
    assert move is None and {board.san(m) for m in alts} == {"cxd4", "exd4"}


def test_an_understood_illegal_move_says_what_the_piece_can_do():
    board = _chess.Board(_D3E3)
    for said in ("pawn e3 to d4", "Pe3d4", "pe3d4"):
        move, alts = _resolve_move(board, said)
        assert move is None and not alts
        assert _why_illegal(board, said) == "The pawn on e3 can move to e4."
    assert "knights that can move are on b1, g1" in _why_illegal(board, "knight to d4")


def test_lone_letter_words_stay_words():
    """Only a file-word + rank-word pair becomes a square: the article "a" and
    the verb "be" must not turn into squares on their own."""
    from experiences.chess.game import fold_spoken_squares
    assert fold_spoken_squares(" be a good pawn ") == " be a good pawn "
    assert fold_spoken_squares(" pawn to dee four ") == " pawn to d4 "
    assert fold_spoken_squares(" knight to foxtrot 3 ") == " knight to f3 "


def test_a_rejected_move_never_invites_a_new_game():
    """Live report: after an illegal move the board reset. The model reached
    for new_game to 'recover'; both the tool and the rejection now say no."""
    import inspect
    from experiences.chess import agent as chess_agent
    src = inspect.getsource(chess_agent)
    assert "Never after a move was illegal" in src
    board_text = inspect.getsource(__import__("experiences.chess.game", fromlist=["x"]))
    assert "Do not start a new game." in board_text and "do not start a new game." in board_text
