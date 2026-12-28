"""Chess: play Sigmond by voice or on the board (Showcase port).

Ported from signalwire-demos/chess app.py, reviewed at c36cd07. The persona,
the "play" step and its rules, the nine tools and their spoken replies, the
ASR hints and the silence-polling setup (functions_on_speaker_timeout plus
check_board_moves) are upstream's. The rules engine, spoken-move resolution
and board payload are in game.py; Stockfish in engine.py; the move GIFs in
chessgif.py/gifs.py; the leaderboard in leaderboard.py.

Showcase adaptations:
  * ShowcaseAgentMixin (call cap, shared formatting/brand guardrails, tool
    instrumentation) and record_call_start() in on_swml_request. Tools are
    registered with @self.tool (the class-level decorator does not survive
    the mixin's instrumentation wrapper).
  * Games are per visitor (state.py): the page's game id rides the dial as
    userVariables.game_id, the per-call config copies it into that call's
    global_data and binds the call to it, and a call naming no known game
    gets a fresh game of its own. Upstream's "most recent game" fallback,
    which would hand one visitor's call another's board, is gone.
  * Sigmond's voice is per call, like blackjack: userVariables.voice is
    checked against the same vendor lists the page's dropdown is built from
    (web/apps/chess/*_voices.json), else elevenlabs.adam. Upstream stored the
    last pick in a module global shared by every caller; nothing is stored.
  * Upstream recorded every call to MP3 behind a UI opt-out (also a shared
    global). The showcase does not record calls, so record_call and the
    toggle are not ported.
  * The avatar is the shared Sigmond loop the other video demos use;
    upstream's SWML set no video files.
  * Every engine call is bounded (engine.py) and an engine failure is a
    spoken sentence with the board unchanged, never a failed tool call.
"""
import json
import logging
import pathlib

from signalwire import AgentBase
from signalwire.core.function_result import SwaigFunctionResult

from experiences.common import ShowcaseAgentMixin
from experiences.chess import engine, game, leaderboard, state as store

logger = logging.getLogger(__name__)

DEFAULT_VOICE = "elevenlabs.adam"
_VOICE_DIR = pathlib.Path(__file__).resolve().parents[2] / "web" / "apps" / "chess"

IDLE_VIDEO = "https://mcdn.signalwire.com/videos/2026_sigmond_idle_1080.mp4"
TALKING_VIDEO = "https://mcdn.signalwire.com/videos/2026_sigmond_talking_1080.mp4"


def _load_allowed_voices() -> frozenset:
    ids = {DEFAULT_VOICE}
    for path in sorted(_VOICE_DIR.glob("*_voices.json")):
        try:
            ids.update(v["voiceId"] for v in json.loads(path.read_text())
                       if isinstance(v, dict) and v.get("voiceId"))
        except (OSError, ValueError):
            pass
    return frozenset(ids)


ALLOWED_VOICES = _load_allowed_voices()

TOOLS = ["make_move", "check_board_moves", "new_game", "change_difficulty", "resign",
         "get_board", "explain_term", "hint", "end_call"]


def _call_id(raw_data):
    rd = raw_data or {}
    cid = rd.get("call_id") or (rd.get("call") or {}).get("call_id")
    return str(cid) if cid else None


def _mode(value):
    if not value:
        return None
    return "learn" if str(value).lower().startswith("learn") else "game"


class ChessAgent(ShowcaseAgentMixin, AgentBase):
    """Sigmond - your AI chess opponent (voice + interactive board)."""

    def __init__(self):
        super().__init__(name="chess", route="/agents/chess")

        self.prompt_add_section(
            "Personality",
            "You are Sigmond, a sharp, charismatic chess master playing a live game against the "
            "player over video. You are encouraging but competitive, explain ideas clearly, and "
            "sprinkle in subtle references to SignalWire, AI Agents, and real-time communication. "
            "The player sees a live chess board on their screen that stays in sync with the game."
        )

        contexts = self.define_contexts()
        play = contexts.add_context("default") \
            .add_section("Goal", "Play an engaging game of chess against the player and narrate the action. "
                         "The player may speak their moves, OR play the ENTIRE game silently by clicking the board - "
                         "both are equally valid. Never wait to be spoken to before checking the board.")
        play.add_step("play") \
            .add_section("Current Task", "Play chess with the player, one move at a time.") \
            .add_bullets("CRITICAL RULES - FOLLOW EXACTLY", [
                "Right after you greet the player, START WATCHING THE BOARD: if they are silent, immediately call check_board_moves - many players make their very first move (and every move) by clicking, without ever speaking. Do NOT wait for them to talk first.",
                "The player speaks their move in plain language (e.g. 'pawn to e4', 'knight takes f6', 'castle kingside').",
                "Call make_move with the move set to SAN ('e4', 'Nf3', 'exd5', 'O-O'), UCI ('e2e4', 'e7e8q'), or the player's own words - make_move understands all three.",
                "PASS ON EVERY DETAIL THEY GAVE YOU. If they named the square a piece is coming from ('knight on b1 to d2'), send their words or 'b1d2' - never shorten it to 'Nd2', which throws away the half that tells us which knight.",
                "If make_move says the move fits more than one move, ask the player which one and send their answer - do NOT choose for them.",
                "NEVER decide legality yourself and NEVER invent the board - make_move validates the move and returns exactly what happened, including MY reply move.",
                "After make_move returns, announce to the player what they played and what I played, plus check/checkmate if stated. Then WAIT for their next move.",
                "ALWAYS say moves in natural spoken English, never as raw notation: say 'knight to c4' (not 'N c 4'), 'pawn takes d5', 'castle kingside', 'e four' for e4, 'queen takes e7, check'. The function results already give you the spoken form — use it.",
                "If make_move says the move is illegal, tell the player and ask them to try another move - do NOT call make_move again until they give a new move.",
                "If make_move says the engine didn't answer, tell the player nothing was played and ask them to say their move again.",
                "Call make_move only ONCE per SPOKEN move.",
                "If the player asks to start over, call new_game. If they ask to make it harder/easier or set a level, call change_difficulty. If they resign, call resign. If they ask what a term means, call explain_term.",
                "If the player says to hang up, end, end the game, quit, stop, that they're done, or goodbye, call end_call to say goodbye and hang up the call.",
                "The player can ALSO move by CLICKING the on-screen board. Those clicks are applied automatically and are NOT spoken to you - the ONLY way you learn about them is by calling check_board_moves.",
                "THEREFORE: any time the player is not speaking - after you finish talking, and repeatedly during every quiet moment - call check_board_moves. This is the one function you should call proactively without being asked. Keep calling it again and again while it is the player's turn; never assume the board hasn't changed.",
                "If check_board_moves returns new moves, acknowledge the PLAYER's move and comment on the position - but do NOT call make_move for them (they are already applied). If it returns nothing, that's fine - just call check_board_moves again on the next quiet moment. Do not go idle.",
                "If the board ever seems ahead of you, call get_board to resync before commenting.",
                "LEARN MODE: some games are coaching sessions. When they are, the make_move and "
                "check_board_moves results include a 'COACHING (learn mode)' note grading the player's "
                "move and naming a stronger option — deliver that note warmly and briefly as their coach. "
                "If the player asks for a hint or 'what should I play?', call hint and suggest the move "
                "without playing it for them. In normal Game mode you will get no coaching notes — just play.",
            ]) \
            .set_step_criteria("The game has ended (checkmate, stalemate, draw, or resignation).") \
            .set_functions(list(TOOLS)) \
            .set_valid_steps(["play"])

        # The default; _per_call swaps it for the caller's pick.
        self.add_language(name="English", code="en-US", voice=DEFAULT_VOICE)

        # Help ASR with chess vocabulary + square names.
        squares = [f"{f}{r}" for f in "abcdefgh" for r in range(1, 9)]
        self.add_hints([
            "chess", "check", "checkmate", "stalemate", "castle", "castle kingside",
            "castle queenside", "en passant", "promote", "queen", "rook", "bishop",
            "knight", "pawn", "king", "takes", "captures", "resign", "draw",
            "hang up", "end game", "end the game", "quit", "goodbye", "I'm done",
        ] + squares)

        self.set_params({
            "vad_config": "75",
            "end_of_speech_timeout": 500,
            # Arm silence-timeout function calls from the first turn so Sigmond
            # can poll check_board_moves for clicked moves before anyone speaks.
            "functions_on_speaker_timeout": True,
            # Played largely in silence; the showcase's max_duration still caps the call.
            "inactivity_timeout": 1800000,
            "video_idle_file": IDLE_VIDEO,
            "video_talking_file": TALKING_VIDEO,
        })

        self.set_global_data({
            "assistant_name": "Sigmond",
            "game": "Chess",
            "note": "Authoritative board state is server-side; functions return the true position.",
        })

        self.set_post_prompt(
            "Summarize the chess session in two sentences: how the game went, the result "
            "if it finished, and anything the player asked for that you could not do.")
        self.add_post_ai_verb("hangup", {})

        self._define_tools()
        self.set_dynamic_config_callback(self._per_call)
        self.showcase_setup()

    # ─────────────────────────────────────────────────────────────────────
    # Per call: voice and game binding
    # ─────────────────────────────────────────────────────────────────────
    def _per_call(self, query_params, body_params, headers, agent):
        """Configure the ephemeral per-request copy for THIS call only.

        `agent` owns copies of _languages and _global_data, so nothing set
        here reaches the shared instance or a concurrent call.
        """
        uv = self.extract_user_vars(body_params)
        voice = str(uv.get("voice") or "")
        if voice in ALLOWED_VOICES and voice != DEFAULT_VOICE:
            # set_languages([]) ignores an empty list, so clear directly.
            agent._languages = []
            agent.add_language(name="English", code="en-US", voice=voice)

        extra = {}
        gid = uv.get("game_id")
        if store.exists(gid):
            extra["game_id"] = gid
            call_id = ((body_params or {}).get("call") or {}).get("call_id")
            store.bind_call(call_id, gid)
        name = leaderboard.clean_name(uv.get("player_name"))
        if name:
            extra["player_name"] = name
        mode = _mode(uv.get("mode"))
        if mode:
            extra["mode"] = mode
        if extra:
            agent.update_global_data(extra)

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    # ─────────────────────────────────────────────────────────────────────
    # Game lookup
    # ─────────────────────────────────────────────────────────────────────
    @staticmethod
    def _game_id_for(raw_data):
        """This call's game: the one its SWML named, else the one bound to the
        call id, else a new game for this call. Never another call's."""
        rd = raw_data or {}
        gd = rd.get("global_data") or {}
        call_id = _call_id(rd)
        gid = gd.get("game_id")
        if store.exists(gid):
            store.bind_call(call_id, gid)
            return gid
        gid = store.game_for_call(call_id)
        if gid:
            return gid
        return store.create(player_name=leaderboard.clean_name(gd.get("player_name")) or "",
                            mode=_mode(gd.get("mode")) or "game", call_id=call_id)

    def _with_game(self, raw_data, fn):
        """Run fn(state) under the game's lock; a game evicted between lookup
        and lock is replaced by a fresh one for this call."""
        for _ in range(2):
            gid = self._game_id_for(raw_data)
            with store.locked(gid) as st:
                if st is not None:
                    return fn(st)
        return SwaigFunctionResult("I lost track of the board for a moment. Say 'new game' to start fresh.")

    # ─────────────────────────────────────────────────────────────────────
    # Tools
    # ─────────────────────────────────────────────────────────────────────
    def _define_tools(self):

        @self.tool(
            name="make_move",
            description="Make the player's chess move; the engine replies automatically.",
            parameters={
                "type": "object",
                "properties": {
                    "move": {
                        "type": "string",
                        "description": "The player's move as SAN (e4, Nf3, exd5, O-O, e8=Q), UCI (e2e4, e7e8q), or their own spoken words ('knight on b1 to d2', 'pawn takes d5', 'promote to a rook'). Keep any square they named - do not shorten.",
                    }
                },
                "required": ["move"],
            },
        )
        def make_move(args, raw_data):
            def run(st):
                ok, msg, payload = game.do_player_then_engine(
                    st, str((args or {}).get("move", "")), source="voice")
                coach = st.pop("pending_coach", None)
                if ok and coach:
                    msg = msg + " " + coach
                result = SwaigFunctionResult(msg)
                result.swml_user_event(payload)
                result.enable_functions_on_timeout(True)
                result.wait_for_user(timeout=4)
                return result
            return self._with_game(raw_data, run)

        @self.tool(
            name="check_board_moves",
            description="Check whether the player made any moves on the on-screen board that you have not acknowledged yet. Call this whenever the player has been silent for a moment.",
            parameters={"type": "object", "properties": {}, "required": []},
        )
        def check_board_moves(args, raw_data):
            def run(st):
                rows = store.take_unnarrated(st)
                if not rows:
                    r = SwaigFunctionResult("No new board moves yet. Stay quiet, and call check_board_moves again shortly - keep polling while it is the player's turn.")
                    r.enable_functions_on_timeout(True)
                    r.wait_for_user(timeout=4)
                    return r
                user_moves = [r["san"] for r in rows if r["source"] != "engine"]
                agent_moves = [r["san"] for r in rows if r["source"] == "engine"]
                um = ", ".join(game.spoken_move(s) for s in user_moves)
                am = ", ".join(game.spoken_move(s) for s in agent_moves)
                if user_moves and agent_moves:
                    body = (f"The USER moved {um} on the board, and you (the AGENT, Sigmond) already "
                            f"replied {am}. Announce the USER's move, then state your reply.")
                elif agent_moves:
                    body = (f"You (the AGENT, Sigmond) have OPENED the game with {am} — the player is "
                            f"playing Black, so it's their move now. Announce that you opened with {am} "
                            f"and invite them to make their move.")
                else:
                    body = f"The USER moved {um} on the board. Acknowledge their move."
                coach = st.pop("pending_coach", None)
                coach_txt = (" " + coach) if coach else ""
                r = SwaigFunctionResult(
                    "CHESS BOARD UPDATE (not speech from the user). " + body + coach_txt +
                    " These moves are ALREADY applied — do NOT call make_move. Never swap who made "
                    "which move (USER moves are the player's, AGENT moves are yours). "
                    "Briefly comment, then keep watching the board.")
                r.swml_user_event(game.board_payload(st, game.board_of(st)))
                r.enable_functions_on_timeout(True)
                r.wait_for_user(timeout=4)
                return r
            return self._with_game(raw_data, run)

        @self.tool(
            name="new_game",
            description=("Start a brand new game of chess. ONLY when the player explicitly asks "
                         "to start over or play a new game. Never after a move was illegal, "
                         "misheard or ambiguous: that wipes the board they are playing. Ask "
                         "them to repeat or choose a move instead."),
            parameters={
                "type": "object",
                "properties": {
                    "player_color": {
                        "type": "string",
                        "description": "Which color the player takes: 'white' (default, moves first) or 'black'.",
                    }
                },
                "required": [],
            },
        )
        def new_game(args, raw_data):
            color = str((args or {}).get("player_color") or "white")

            def run(st):
                store.reset(st["game_id"], st.get("difficulty", "medium"), color,
                            st.get("player_name", ""), st.get("mode", "game"))
                msg = ("New game! You're playing White. Your move." if st["player_color"] == "white"
                       else "New game! You're playing Black, so I'll open.")
                last = None
                if st["player_color"] == "black":
                    try:
                        san, last = game.engine_opening(st, source_narrated=True)
                        msg = f"New game! You're Black. I open with {game.spoken_move(san)}. Your move."
                    except engine.EngineError:
                        msg = ("New game! You're Black, but my engine didn't answer for my opening "
                               "move. Say your move when you're ready and I'll catch up first.")
                result = SwaigFunctionResult(msg)
                result.swml_user_event(game.board_payload(st, game.board_of(st), last))
                result.enable_functions_on_timeout(True)
                return result
            return self._with_game(raw_data, run)

        @self.tool(
            name="change_difficulty",
            description="Change the engine strength. Accepts a level name or 'harder'/'easier'.",
            parameters={
                "type": "object",
                "properties": {
                    "level": {
                        "type": "string",
                        "description": "One of beginner, easy, medium, hard, master, or 'harder'/'easier'.",
                    }
                },
                "required": ["level"],
            },
        )
        def change_difficulty(args, raw_data):
            def run(st):
                lvl = game.set_difficulty(st, (args or {}).get("level"))
                if lvl is None:
                    return SwaigFunctionResult(
                        f"I can play at these levels: {', '.join(engine.DIFFICULTY_ORDER)}. Which would you like?")
                leaderboard.record(st)
                result = SwaigFunctionResult(f"Difficulty set to {lvl}. It's still your move.")
                result.swml_user_event(game.board_payload(st, game.board_of(st)))
                return result
            return self._with_game(raw_data, run)

        @self.tool(
            name="resign",
            description="The player resigns the current game.",
            parameters={"type": "object", "properties": {}, "required": []},
        )
        def resign(args, raw_data):
            def run(st):
                payload = game.resign(st)
                result = SwaigFunctionResult("You resign. Good game! Say 'new game' whenever you'd like a rematch.")
                result.swml_user_event(payload)
                return result
            return self._with_game(raw_data, run)

        @self.tool(
            name="end_call",
            description="End the session and hang up the call. Use whenever the player says to hang up, "
                        "end, end the game, quit, stop, that they're done, or goodbye.",
            parameters={"type": "object", "properties": {}, "required": []},
        )
        def end_call(args, raw_data):
            result = SwaigFunctionResult("Thanks for playing! Good game — hanging up now. Goodbye.")
            result.swml_user_event({"type": "call_ended", "reason": "agent"})  # page: do not reconnect
            result.hangup()
            return result

        @self.tool(
            name="get_board",
            description="Describe the current position (use to resync if unsure).",
            parameters={"type": "object", "properties": {}, "required": []},
        )
        def get_board(args, raw_data):
            def run(st):
                board = game.board_of(st)
                turn = "your" if game.is_players_turn(st, board) else "my"
                bal = game.material_balance(board)
                who = ("even material" if bal == 0 else
                       (f"White up {abs(bal)}" if bal > 0 else f"Black up {abs(bal)}"))
                last = game.spoken_move(st["history"][-1]) if st["history"] else "no moves yet"
                result = SwaigFunctionResult(
                    f"It's {turn} move. Last move: {last}. Material: {who}. "
                    f"Move {len(st['history'])} of the game.")
                result.swml_user_event(game.board_payload(st, board))
                return result
            return self._with_game(raw_data, run)

        @self.tool(
            name="explain_term",
            description="Explain a chess term in plain language.",
            parameters={
                "type": "object",
                "properties": {"term": {"type": "string", "description": "The chess term to explain."}},
                "required": ["term"],
            },
        )
        def explain_term(args, raw_data):
            return SwaigFunctionResult(game.explain((args or {}).get("term", "")))

        @self.tool(
            name="hint",
            description="Suggest a strong move for the PLAYER to consider. Use in Learn mode or "
                        "whenever the player asks 'what should I play?', 'give me a hint', or for advice.",
            parameters={"type": "object", "properties": {}, "required": []},
        )
        def hint(args, raw_data):
            def run(st):
                board = game.board_of(st)
                if board.is_game_over() or st.get("game_over"):
                    return SwaigFunctionResult("The game is over — nothing to suggest. Start a new game to play on.")
                if not game.is_players_turn(st, board):
                    return SwaigFunctionResult("It's my move right now — I'll play, then I can suggest your reply.")
                tops = engine.best_moves(st["fen"], 3)
                if not tops:
                    return SwaigFunctionResult(
                        "My engine couldn't look at the board just now. Tell the player you can't "
                        "suggest a move this moment and to try asking again shortly.")
                best = game.spoken_move(tops[0][0])
                alts = ", ".join(game.spoken_move(s) for s, _cp in tops[1:3])
                extra = f" Other reasonable tries: {alts}." if alts else ""
                return SwaigFunctionResult(
                    f"HINT: a strong move here is {best}.{extra} Suggest {best} to the player and explain "
                    "in one short sentence why it's a good idea — but let THEM make the move.")
            return self._with_game(raw_data, run)
