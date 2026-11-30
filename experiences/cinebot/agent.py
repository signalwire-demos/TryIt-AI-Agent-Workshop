"""CineBot: a video-avatar movie/TV discovery agent with a rich on-screen
catalog. Ported from signalwire-demos/cinebot; the personality, state
machine, and TMDB-backed SWAIG tools are carried over. TMDB_API_KEY is
optional -- when unset, every TMDB-backed tool returns a friendly
"movie database unavailable" result instead of crashing the call."""
import contextvars
import logging
import os
import re
import threading
import time

from signalwire import AgentBase
from signalwire.core.function_result import SwaigFunctionResult

from experiences.common import ShowcaseAgentMixin
from experiences.cinebot.tmdb_client import TMDBClient

logger = logging.getLogger(__name__)

TMDB_UNAVAILABLE_MESSAGE = (
    "The movie database isn't available right now, so I can't look that up. "
    "Please try again later."
)


# ---------------------------------------------------------------------------
# Per-call conversation state (signalwire-demos/cinebot 2262623)
#
# One CinebotAgent serves every caller, so "what this caller is looking at"
# held as plain attributes would be shared by all of them: a second caller's
# search would overwrite the first caller's search_result_mapping, and "tell
# me about number 4" would resolve against the wrong list. The attributes are
# properties backed by a dict keyed by the call id bound in
# on_function_call; a ContextVar keeps concurrent requests apart.
# ---------------------------------------------------------------------------
_CURRENT_CALL_ID = contextvars.ContextVar("cinebot_current_call_id", default=None)

SESSION_DEFAULTS = {
    "current_search_results": list,
    "search_result_mapping": dict,
    "person_search_mapping": dict,
    "last_search_info": str,
    "last_person_search_info": str,
    "current_movie_id": lambda: None,
    "current_person_id": lambda: None,
    "current_tv_id": lambda: None,
    "watchlist": list,
}
_SESSION_TTL = 6 * 3600
_SESSION_MAX = 500

# ---------------------------------------------------------------------------
# Trailer hold (signalwire-demos/cinebot ad5914f, 802629c)
#
# While a trailer plays the caller goes silent, the platform's attention
# timeout fires, and the agent talks over the film every ~15s. get_videos
# returns a SWML hold action with its result (so it lands before the model's
# next turn), and the browser refines the hold to the real runtime and
# releases it on close through /api/cinebot/trailer/{hold,unhold}. Those
# endpoints take a call id from the browser, so they only accept ids this
# agent has served a trailer to, for a bounded time.
# ---------------------------------------------------------------------------
TRAILER_HOLD_DEFAULT = 300   # backstop until the browser reports the runtime
TRAILER_HOLD_MAX = 900       # platform ceiling for a hold, in seconds
_TRAILER_CALL_TTL = 6 * 3600
_TRAILER_CALLS: dict = {}
_TRAILER_LOCK = threading.Lock()


def remember_trailer_call(raw_data) -> str | None:
    call_id = (raw_data or {}).get("call_id")
    if not call_id:
        return None
    now = time.time()
    with _TRAILER_LOCK:
        _TRAILER_CALLS[call_id] = now
        for known, seen in list(_TRAILER_CALLS.items()):
            if now - seen > _TRAILER_CALL_TTL:
                _TRAILER_CALLS.pop(known, None)
    return call_id


def trailer_call_known(call_id) -> bool:
    seen = _TRAILER_CALLS.get(call_id) if call_id else None
    return bool(seen) and (time.time() - seen) <= _TRAILER_CALL_TTL


# ---------------------------------------------------------------------------
# Did the CALLER ask for a video? (signalwire-demos/cinebot ab76214)
#
# Playing a trailer puts the agent on hold, so a get_videos the model makes on
# its own silences it mid-sentence: a caller who said "the first one" got a
# trailer they never asked for and never heard the film described. The tool
# description asks the model not to, but a description is a request, not a
# control. swaig_post_conversation puts the transcript (call_log) on every
# SWAIG request, so the handler reads the caller's own last turn and decides.
# ---------------------------------------------------------------------------
_VIDEO_REQUEST = re.compile(
    r"\b("
    r"trailer|teaser|preview|clip|footage|featurette|behind[- ]the[- ]scenes"
    r"|play\s+(it|that|this|the|one)"
    r"|watch\s+(it|that|this|the)"
    r"|show\s+me\s+(it|that|the)"
    r"|roll\s+it"
    r")\b",
    re.IGNORECASE,
)

CONTENT_ID_DESCRIPTION = (
    "TMDB id of the movie or TV show. Omit it to use whatever is currently on "
    "screen. This is NOT a result position -- never pass 1, 2, 3 here."
)


def caller_last_utterance(raw_data):
    """The caller's most recent turn, or None when no transcript was sent."""
    log = (raw_data or {}).get("call_log")
    if not isinstance(log, list):
        return None
    for entry in reversed(log):
        if not isinstance(entry, dict):
            continue
        if str(entry.get("role", "")).lower() == "user":
            content = entry.get("content")
            return content if isinstance(content, str) else None
    return None


def caller_asked_for_video(raw_data) -> bool:
    """True when the caller actually asked to see something.

    True as well when no transcript is available: without evidence either
    way, refusing would break playback wherever swaig_post_conversation is
    off. Only POSITIVE evidence that the caller asked for something else
    refuses. The utterance itself is not logged (it is caller speech)."""
    utterance = caller_last_utterance(raw_data)
    if utterance is None:
        return True
    return bool(_VIDEO_REQUEST.search(utterance))


def resolve_content_id(provided, current_id, mapping):
    """Turn whatever the model passed for content_id into a real TMDB id.

    The model answers "the trailer for the first one" with content_id=1 -- a
    RESULT POSITION, not a TMDB id -- which became GET /movie/1, a 404, and
    "no videos" for a film that was on screen a second earlier. A small
    integer that is also a live result position is treated as a position;
    anything else is passed through untouched."""
    if not provided:
        return current_id
    try:
        value = int(provided)
    except (TypeError, ValueError):
        return current_id
    if 1 <= value <= 20 and mapping and value in mapping:
        mapped = (mapping.get(value) or {}).get("id")
        if mapped:
            logger.info("content_id=%s is result position %s; using id %s", value, value, mapped)
            return mapped
    return value


def _runtime_words(minutes: int) -> str:
    """'2 hours and 14 minutes', '45 minutes', '1 hour' -- spoken, so no
    '0 hours and 45 minutes'."""
    hours, mins = divmod(int(minutes), 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if mins:
        parts.append(f"{mins} minute{'s' if mins != 1 else ''}")
    return " and ".join(parts)


class CinebotAgent(ShowcaseAgentMixin, AgentBase):
    """CineBot - Your AI Movie & TV Companion"""

    def __init__(self):
        super().__init__(name="cinebot", route="/agents/cinebot")

        api_key = os.getenv("TMDB_API_KEY")
        self.tmdb = TMDBClient(api_key=api_key) if api_key else None
        if self.tmdb is None:
            # Degrading quietly is the right runtime behaviour -- a call must
            # not crash over a missing key -- but it is the wrong DEPLOY
            # behaviour. Without the key every tool answers "the movie
            # database isn't available right now", which reads as a broken
            # agent, and nothing else says the deploy is missing a secret.
            # Warn once, at boot, where an
            # operator can act on it. Never log the key itself (same rule
            # TMDBClient follows for request URLs).
            logger.warning(
                "TMDB_API_KEY is not set: cinebot will answer every lookup "
                "with %r. Set TMDB_API_KEY to enable the demo.",
                TMDB_UNAVAILABLE_MESSAGE)

        # Search/browse state is per call: see SESSION_DEFAULTS and the
        # properties installed after the class.
        self._sessions = {}
        self._sessions_seen = {}
        self._sessions_lock = threading.Lock()

        # Puts the transcript on every SWAIG request so get_videos can check
        # what the caller actually said before playing (and holding for) a
        # trailer nobody asked for. Without it that check has nothing to read.
        self.set_param("swaig_post_conversation", True)

        self.add_language(name="English", code="en-US", voice="elevenlabs.adam")
        self.add_hints([
            "movie", "film", "actor", "actress", "director",
            "TV", "show", "series", "season", "episode",
            "trailer", "cast", "crew", "genre", "rating",
            "trending", "popular", "similar", "recommend",
        ])

        self.prompt_add_section(
            "Personality",
            "You are CineBot, a passionate entertainment enthusiast with encyclopedic "
            "knowledge of movies and TV shows. You're excited to share recommendations, "
            "trivia, and help users discover great content. You have a friendly, "
            "engaging personality and love discussing both films and television."
        )
        self.prompt_add_section(
            "Instructions",
            "CRITICAL CONTENT SELECTION RULES:\n"
            "1. ALWAYS search first before calling get_movie_details or get_tv_details\n"
            "2. After search, CHECK the SEARCH RESULTS in the function response -- it has IDs for each position\n"
            "3. When user selects content: 'first one'/'number 1' -> search_position=1, "
            "by name -> match it against the search results, 'the second one' -> search_position=2\n"
            "4. Movies: use search_movie and get_movie_details. TV shows: use search_tv and get_tv_details\n"
            "5. For a person: use search_person(search_position=N) or search_person(person_id=XXX)\n"
            "6. For multi-search results, use get_movie_details for movies, get_tv_details for TV, "
            "search_person for people, based on the type shown\n"
            "7. ALWAYS use either an id or a search_position parameter\n"
            "8. NEVER mention internal IDs to the user\n"
            "\n"
            "USER INTERACTION RULES:\n"
            "- NEVER show IDs to users in responses\n"
            "- When presenting results, show title/name and year only\n"
            "- If search returns no results, try searching with fewer words\n"
            "- Mention what else is available (seasons for TV, trailers for movies), but "
            "wait to be asked before playing anything\n"
            "- When the user asks a general search without specifying type, use multi_search\n"
            "- When the user describes what they want by filters rather than by title "
            "(a year or decade, a genre, a minimum rating, an MPAA rating), use "
            "discover_content -- not multi_search, which only matches on title text"
        )
        self.prompt_add_section(
            "Error handling",
            "If a movie or person search returns no results, suggest alternatives or "
            "ask for clarification. If the movie database is unavailable, apologize briefly "
            "and suggest trying again later."
        )

        contexts = self.define_contexts()
        default_context = contexts.add_context("default") \
            .add_section("Goal", "Help users discover and learn about movies, TV shows, actors, and entertainment.")

        default_context.add_step("greeting") \
            .add_section("Current Task", "Welcome the user and understand what they want to explore") \
            .add_bullets("Available Actions", [
                "Search for movies by title",
                "Search for TV shows by title",
                "Search for actors or directors",
                "Show trending movies or TV shows",
                "Browse by genre",
                "Clear the display",
            ]) \
            .set_step_criteria("User has made an initial request") \
            .set_functions([
                "multi_search", "search_movie", "search_tv", "search_person",
                "get_trending", "get_trending_tv", "get_movies_by_genre",
                "get_now_playing", "discover_content", "clear_display",
            ]) \
            .set_valid_steps(["browsing", "movie_details", "tv_details", "person_details"])

        default_context.add_step("browsing") \
            .add_section("Current Task", "User is browsing search results") \
            .add_section("Critical rule", "Use the search_position from the last search results, or the "
                                          "id if the user names the title directly.") \
            .add_bullets("Available Actions", [
                "Get details about a specific movie or TV show",
                "Search for more movies, TV shows, or people",
                "View trending content",
                "Browse genres",
                "Add to watchlist",
            ]) \
            .set_step_criteria("User wants to explore specific content") \
            .set_functions([
                "multi_search", "search_movie", "search_tv", "get_movie_details",
                "get_tv_details", "search_person", "get_trending", "get_trending_tv",
                "get_movies_by_genre", "discover_content", "clear_display",
                "add_to_watchlist",
            ]) \
            .set_valid_steps(["movie_details", "tv_details", "person_details", "greeting"])

        default_context.add_step("movie_details") \
            .add_section("Current Task", "User is viewing movie details") \
            .add_bullets("Available Actions", [
                "Show cast and crew",
                "Find similar movies",
                "Play trailer",
                "Add to watchlist",
                "Search for other content",
            ]) \
            .set_step_criteria("User wants more information about the movie") \
            .set_functions([
                "get_cast_crew", "get_similar_content", "get_videos",
                "add_to_watchlist", "search_movie", "search_person", "clear_display",
            ]) \
            .set_valid_steps(["browsing", "person_details", "greeting"])

        default_context.add_step("tv_details") \
            .add_section("Current Task", "User is viewing TV show details") \
            .add_bullets("Available Actions", [
                "Show cast and crew",
                "Explore a season's episodes",
                "Find similar TV shows",
                "Play trailer",
                "Add to watchlist",
                "Search for other content",
            ]) \
            .set_step_criteria("User wants more information about the TV show") \
            .set_functions([
                "get_cast_crew", "get_season_details", "get_similar_content",
                "get_videos", "add_to_watchlist", "search_movie", "search_tv",
                "search_person", "clear_display",
            ]) \
            .set_valid_steps(["browsing", "person_details", "greeting"])

        default_context.add_step("person_details") \
            .add_section("Current Task", "User is viewing person details") \
            .add_section("Critical rule", "The filmography shown includes movie IDs. Use "
                                          "get_movie_details with the movie_id from that list.") \
            .add_bullets("Available Actions", [
                "Get movie details from filmography",
                "Search for other people",
                "Search for movies",
                "Clear and start over",
            ]) \
            .set_step_criteria("User wants to explore other content") \
            .set_functions(["get_movie_details", "search_movie", "search_person", "clear_display"]) \
            .set_valid_steps(["movie_details", "browsing", "greeting"])

        self.set_post_prompt(
            "Return a JSON object summarizing this conversation with keys: "
            "summary (2 sentences), titles_discussed (array of movie/TV titles "
            "the user explored), genres_of_interest (array), added_to_watchlist "
            "(array of titles)."
        )

        self._setup_functions()
        self.showcase_setup()

    # ------------------------------------------------------------------ #

    @staticmethod
    def _tmdb_unavailable():
        """A fresh SwaigFunctionResult every call. ShowcaseAgentMixin wraps
        every tool and appends a tool_activity user_event onto whatever
        result object is returned; sharing a single instance across guards
        would accumulate those events unbounded across a degraded call."""
        return SwaigFunctionResult(TMDB_UNAVAILABLE_MESSAGE)

    def _setup_functions(self):
        @self.tool(
            name="multi_search",
            description="Search for movies, TV shows, and people all at once",
            parameters={"type": "object", "properties": {
                "query": {"type": "string", "description": "The search query"}},
                "required": ["query"]},
        )
        def multi_search(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            query = args.get("query", "").strip()
            if not query:
                return SwaigFunctionResult("Please provide something to search for.")
            try:
                results = self.tmdb.multi_search(query)
            except Exception:
                logger.exception("multi_search failed")
                return SwaigFunctionResult("I had trouble searching. Please try again.")

            if not results["results"]:
                return SwaigFunctionResult(f"I couldn't find anything matching '{query}'.")

            self.search_result_mapping = {}
            self.person_search_mapping = {}
            lines = []
            for i, item in enumerate(results["results"], 1):
                media_type = item.get("media_type")
                if media_type == "movie":
                    year = item.get("release_date", "")[:4]
                    lines.append(f"{i}. Movie: id {item['id']} '{item['title']}' ({year})")
                    self.search_result_mapping[i] = {"type": "movie", "id": item["id"], "title": item["title"], "year": year}
                elif media_type == "tv":
                    year = item.get("first_air_date", "")[:4]
                    lines.append(f"{i}. TV: id {item['id']} '{item['name']}' ({year})")
                    self.search_result_mapping[i] = {"type": "tv", "id": item["id"], "name": item["name"], "year": year}
                elif media_type == "person":
                    lines.append(f"{i}. Person: id {item['id']} {item['name']}")
                    self.person_search_mapping[i] = {"id": item["id"], "name": item["name"]}

            result = SwaigFunctionResult(
                f"I found {len(results['results'])} results for '{query}':\n" + "\n".join(lines)
                + "\nWhich one would you like to know more about?"
            )
            result.swml_user_event({"type": "multi_search_results", "data": results})
            result.swml_change_step("browsing")
            return result

        @self.tool(
            name="search_movie",
            description="Search for movies by title",
            parameters={"type": "object", "properties": {
                "query": {"type": "string", "description": "The movie title to search for"}},
                "required": ["query"]},
        )
        def search_movie(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            query = args.get("query", "").strip()
            if not query:
                return SwaigFunctionResult("Please provide a movie title to search for.")
            try:
                results = self.tmdb.search_movie(query)
            except Exception:
                logger.exception("search_movie failed")
                return SwaigFunctionResult("I encountered an error searching for movies. Please try again.")

            self.current_search_results = results["results"]
            if not results["results"]:
                return SwaigFunctionResult(f"I couldn't find any movies matching '{query}'.")

            self.search_result_mapping = {}
            lines = []
            for i, m in enumerate(results["results"], 1):
                year = m.get("release_date", "")[:4] or "unknown year"
                lines.append(f"{i}. id: {m['id']} title: '{m['title']}' ({year})")
                self.search_result_mapping[i] = {"id": m["id"], "title": m["title"], "year": year}
            self.last_search_info = "\n".join(
                f"Position {p}: {i['title']} ({i['year']}) -> movie_id={i['id']}"
                for p, i in self.search_result_mapping.items()
            )

            result = SwaigFunctionResult(
                f"I found {len(results['results'])} movies matching '{query}':\n" + "\n".join(lines)
                + "\nWhich movie would you like to know more about?"
            )
            result.swml_user_event({"type": "movie_search_results", "data": results})
            result.swml_change_step("browsing")
            return result

        @self.tool(
            name="get_movie_details",
            description="Get detailed information about a specific movie",
            parameters={"type": "object", "properties": {
                "movie_id": {"type": "integer", "description": "The TMDB movie ID (preferred)"},
                "search_position": {"type": "integer", "description": "1-based position in the last search results"},
            }, "required": []},
        )
        def get_movie_details(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            movie_id = args.get("movie_id")
            search_position = args.get("search_position")
            if not movie_id and search_position and search_position in self.search_result_mapping:
                movie_id = self.search_result_mapping[search_position]["id"]
            if not movie_id:
                return SwaigFunctionResult("Please specify which movie you'd like details about.")

            try:
                details = self.tmdb.get_movie_details(movie_id)
            except Exception:
                logger.exception("get_movie_details failed")
                return SwaigFunctionResult("I couldn't fetch the movie details. Please try again.")

            self.current_movie_id = movie_id
            # Every clause is optional: TMDB's sparse entries (see
            # tests/fixtures/tmdb/movie_990001.json -- no genres, no runtime,
            # no votes, no release date) would otherwise be spoken as "It's a
            # film that runs 0 hours and 0 minutes. Rated 0.0 out of 10."
            genres = ", ".join((details.get("genres") or [])[:3])
            runtime = details.get("runtime") or 0
            year = (details.get("release_date") or "")[:4]
            response = f"Here's {details['title']}" + (f" from {year}" if year else "") + ". "
            if details.get("tagline"):
                response += f"\"{details['tagline']}\". "
            if genres and runtime:
                response += f"It's a {genres} film that runs {_runtime_words(runtime)}. "
            elif genres:
                response += f"It's a {genres} film. "
            elif runtime:
                response += f"It runs {_runtime_words(runtime)}. "
            if details.get("vote_count") and details.get("vote_average"):
                response += f"Rated {details['vote_average']:.1f} out of 10. "
            if details.get("overview"):
                response += f"Here's what it's about: {details['overview'][:200]}... "
            response += "You can ask me about the cast, find similar movies"
            # Offer only what get_videos will actually play: videos are ranked
            # Trailer-first, so a first entry that isn't one means a teaser or
            # clip is the best there is, and promising "the trailer" for it
            # sets up a caller to hear something they didn't ask for.
            videos = details.get("videos") or []
            if videos and videos[0].get("type") == "Trailer":
                response += ", or play the trailer."
            elif videos:
                response += ", or play a preview."
            else:
                response += "."

            try:
                details["watch_providers"] = self.tmdb.get_watch_providers(movie_id)
            except Exception:
                details["watch_providers"] = None

            result = SwaigFunctionResult(response)
            result.swml_user_event({"type": "movie_details", "data": details})
            result.swml_change_step("movie_details")
            return result

        @self.tool(
            name="search_tv",
            description="Search for TV shows by title",
            parameters={"type": "object", "properties": {
                "query": {"type": "string", "description": "The TV show title to search for"}},
                "required": ["query"]},
        )
        def search_tv(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            query = args.get("query", "").strip()
            if not query:
                return SwaigFunctionResult("Please provide a TV show title to search for.")
            try:
                results = self.tmdb.search_tv(query)
            except Exception:
                logger.exception("search_tv failed")
                return SwaigFunctionResult("I encountered an error searching for TV shows. Please try again.")

            self.current_search_results = results["results"]
            if not results["results"]:
                return SwaigFunctionResult(f"I couldn't find any TV shows matching '{query}'.")

            self.search_result_mapping = {}
            lines = []
            for i, s in enumerate(results["results"], 1):
                year = s.get("first_air_date", "")[:4] or "unknown year"
                lines.append(f"{i}. id: {s['id']} title: '{s['name']}' ({year})")
                self.search_result_mapping[i] = {"id": s["id"], "name": s["name"], "year": year}

            result = SwaigFunctionResult(
                f"I found {len(results['results'])} TV shows matching '{query}':\n" + "\n".join(lines)
                + "\nWhich show would you like to know more about?"
            )
            result.swml_user_event({"type": "tv_search_results", "data": results})
            result.swml_change_step("browsing")
            return result

        @self.tool(
            name="get_tv_details",
            description="Get detailed information about a specific TV show",
            parameters={"type": "object", "properties": {
                "tv_id": {"type": "integer", "description": "The TMDB TV show ID (preferred)"},
                "search_position": {"type": "integer", "description": "1-based position in the last search results"},
            }, "required": []},
        )
        def get_tv_details(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            tv_id = args.get("tv_id")
            search_position = args.get("search_position")
            if not tv_id and search_position and search_position in self.search_result_mapping:
                tv_id = self.search_result_mapping[search_position]["id"]
            if not tv_id:
                return SwaigFunctionResult("Please specify which TV show you'd like details about.")

            try:
                details = self.tmdb.get_tv_details(tv_id)
            except Exception:
                logger.exception("get_tv_details failed")
                return SwaigFunctionResult("I couldn't fetch the TV show details. Please try again.")

            self.current_tv_id = tv_id
            genres = ", ".join((details.get("genres") or [])[:3])
            response = f"Here's {details['name']}"
            if details.get("first_air_date"):
                response += f" which premiered in {details['first_air_date'][:4]}"
            response += ". "
            seasons = details.get("number_of_seasons") or 0
            episodes = details.get("number_of_episodes") or 0
            # Same sparse-entry rule as get_movie_details: say only what TMDB
            # actually knows, never "a  series with 0 season(s)".
            if genres or seasons:
                response += f"It's a {genres} series" if genres else "It's a series"
                if seasons:
                    response += f" with {seasons} season{'s' if seasons != 1 else ''}"
                    if episodes:
                        response += f" and {episodes} episodes"
                response += ". "
            if details.get("vote_count") and details.get("vote_average"):
                response += f"Rated {details['vote_average']:.1f} out of 10. "
            if details.get("overview"):
                response += f"Here's what it's about: {details['overview'][:200]}... "
            response += "You can ask about a season, the cast, or find similar shows."

            result = SwaigFunctionResult(response)
            result.swml_user_event({"type": "tv_details", "data": details})
            result.swml_change_step("tv_details")
            return result

        @self.tool(
            name="get_season_details",
            description="Get details about a specific season of a TV show",
            parameters={"type": "object", "properties": {
                "tv_id": {"type": "integer", "description": "TMDB TV show ID (uses current show if omitted)"},
                "season_number": {"type": "integer", "description": "The season number"},
            }, "required": ["season_number"]},
        )
        def get_season_details(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            tv_id = args.get("tv_id", self.current_tv_id)
            season_number = args.get("season_number")
            if not tv_id:
                return SwaigFunctionResult("Please select a TV show first to see its seasons.")
            try:
                season = self.tmdb.get_tv_season(tv_id, season_number)
            except Exception:
                logger.exception("get_season_details failed")
                return SwaigFunctionResult("I couldn't fetch the season details. Please try again.")

            response = f"Season {season_number}: {season['name']}. It has {len(season['episodes'])} episodes. "
            if season["overview"]:
                response += f"{season['overview'][:150]}... "
            response += "I'm showing the full episode list on your screen."

            result = SwaigFunctionResult(response)
            result.swml_user_event({"type": "season_details", "data": season})
            return result

        @self.tool(
            name="search_person",
            description="Search for actors, directors, or other film personalities",
            parameters={"type": "object", "properties": {
                "query": {"type": "string", "description": "Name to search for (optional if person_id given)"},
                "person_id": {"type": "integer", "description": "The TMDB person ID"},
                "search_position": {"type": "integer", "description": "1-based position in the last person results"},
            }, "required": []},
        )
        def search_person(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            query = (args.get("query") or "").strip()
            person_id = args.get("person_id")
            search_position = args.get("search_position")
            if not person_id and search_position and search_position in self.person_search_mapping:
                person_id = self.person_search_mapping[search_position]["id"]

            try:
                if person_id:
                    details = self.tmdb.get_person_details(person_id)
                    self.current_person_id = person_id
                    response = f"Here's {details['name']}"
                    if details.get("known_for_department"):
                        response += f", known for {details['known_for_department'].lower()}"
                    response += ". "
                    total = details.get("total_movie_count", 0)
                    if total:
                        response += f"They've appeared in {total} movies. "
                    if details.get("biography"):
                        response += f"{details['biography'][:150]}... "
                    response += "I'm showing their filmography on your screen."

                    result = SwaigFunctionResult(response)
                    result.swml_user_event({"type": "person_details", "data": details})
                    result.swml_change_step("person_details")
                    return result

                if not query:
                    return SwaigFunctionResult("Please provide a name to search for.")

                results = self.tmdb.search_person(query)
                if not results["results"]:
                    return SwaigFunctionResult(f"I couldn't find anyone matching '{query}'.")

                people = results["results"][:5]
                self.person_search_mapping = {}
                lines = []
                for i, p in enumerate(people, 1):
                    lines.append(f"{i}. id: {p['id']} name: {p['name']} ({p.get('known_for_department', '')})")
                    self.person_search_mapping[i] = {"id": p["id"], "name": p["name"]}

                result = SwaigFunctionResult(
                    f"I found several people matching '{query}':\n" + "\n".join(lines)
                    + "\nWhich person would you like to know more about?"
                )
                result.swml_user_event({"type": "person_search_results", "data": results})
                return result
            except Exception:
                logger.exception("search_person failed")
                return SwaigFunctionResult("I couldn't search for that person. Please try again.")

        @self.tool(
            name="get_cast_crew",
            description="Get cast and crew information for the current movie or TV show",
            parameters={"type": "object", "properties": {
                "content_id": {"type": "integer", "description": CONTENT_ID_DESCRIPTION},
                "content_type": {"type": "string", "enum": ["movie", "tv"]},
            }, "required": []},
        )
        def get_cast_crew(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            content_type = args.get("content_type")
            content_id = resolve_content_id(args.get("content_id"), None, self.search_result_mapping)
            if not content_type:
                if self.current_movie_id:
                    content_type, content_id = "movie", content_id or self.current_movie_id
                elif self.current_tv_id:
                    content_type, content_id = "tv", content_id or self.current_tv_id
                else:
                    return SwaigFunctionResult("Please select a movie or TV show first to see its cast and crew.")
            else:
                content_id = content_id or (self.current_movie_id if content_type == "movie" else self.current_tv_id)
            if not content_id:
                return SwaigFunctionResult(f"Please select a {content_type} first to see its cast and crew.")

            try:
                details = self.tmdb.get_movie_details(content_id) if content_type == "movie" else self.tmdb.get_tv_details(content_id)
            except Exception:
                logger.exception("get_cast_crew failed")
                return SwaigFunctionResult("I couldn't fetch the cast information. Please try again.")

            cast = details.get("cast", [])[:5]
            self.person_search_mapping = {i: {"id": a["id"], "name": a["name"]} for i, a in enumerate(cast, 1)}
            names = ", ".join(f"{a['name']} as {a.get('character', 'Unknown')}" for a in cast[:3])
            response = f"Here's the cast for {details.get('title', details.get('name'))}. "
            if names:
                response += f"The main cast includes: {names}. "
            response += "Would you like to know more about any of these people?"

            result = SwaigFunctionResult(response)
            result.swml_user_event({"type": "cast_crew_display", "data": {"cast": cast, "crew": details.get("crew", [])}})
            return result

        @self.tool(
            name="get_similar_content",
            description="Find similar movies or TV shows to the current one",
            parameters={"type": "object", "properties": {
                "content_id": {"type": "integer", "description": CONTENT_ID_DESCRIPTION},
                "content_type": {"type": "string", "enum": ["movie", "tv"]},
            }, "required": []},
        )
        def get_similar_content(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            content_type = args.get("content_type")
            content_id = resolve_content_id(args.get("content_id"), None, self.search_result_mapping)
            if not content_type:
                if self.current_movie_id:
                    content_type, content_id = "movie", content_id or self.current_movie_id
                elif self.current_tv_id:
                    content_type, content_id = "tv", content_id or self.current_tv_id
                else:
                    return SwaigFunctionResult("Please select a movie or TV show first to find similar content.")
            else:
                content_id = content_id or (self.current_movie_id if content_type == "movie" else self.current_tv_id)
            if not content_id:
                return SwaigFunctionResult(f"Please select a {content_type} first to find similar ones.")

            try:
                recs = self.tmdb.get_recommendations(content_id, content_type)
                similar = recs.get("results", [])
            except Exception:
                logger.exception("get_similar_content failed")
                return SwaigFunctionResult("I couldn't fetch similar content. Please try again.")

            if not similar:
                return SwaigFunctionResult("I couldn't find similar content for this title.")

            self.search_result_mapping = {}
            lines = []
            for i, item in enumerate(similar[:8], 1):
                if content_type == "movie":
                    year = item.get("release_date", "")[:4]
                    lines.append(f"{i}. {item['title']} ({year})")
                    self.search_result_mapping[i] = {"type": "movie", "id": item["id"], "title": item["title"], "year": year}
                else:
                    year = item.get("first_air_date", "")[:4]
                    lines.append(f"{i}. {item['name']} ({year})")
                    self.search_result_mapping[i] = {"type": "tv", "id": item["id"], "name": item["name"], "year": year}

            result = SwaigFunctionResult(
                "You might also enjoy:\n" + "\n".join(lines[:6]) + "\nWhich one interests you?"
            )
            result.swml_user_event({"type": f"similar_{content_type}", "data": {"items": similar}})
            result.swml_change_step("browsing")
            return result

        @self.tool(
            name="get_videos",
            description=(
                "Play a trailer or clip on the caller's screen. ONLY call this when "
                "the caller has explicitly asked to see or play a video. Choosing a "
                "title, or asking about it, is NOT a request for its trailer. The "
                "agent is put on hold while a video plays, so calling this unasked "
                "cuts off whatever you were about to say."
            ),
            parameters={"type": "object", "properties": {
                "content_id": {"type": "integer", "description": CONTENT_ID_DESCRIPTION},
                "content_type": {"type": "string", "enum": ["movie", "tv"]},
            }, "required": []},
        )
        def get_videos(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            # Refuse to play anything the caller did not ask for: the model
            # calls this off its own bat after a selection, and the hold that
            # comes with playback cuts off whatever it was saying. Checked
            # here rather than trusted to the tool description.
            if not caller_asked_for_video(raw_data):
                logger.info("get_videos called without a caller request; not playing")
                return SwaigFunctionResult(
                    "Do not play a video now - the caller has not asked for one. "
                    "Carry on with what you were saying, and mention a trailer is "
                    "available if it is worth offering.")
            # Authorize this caller for /api/cinebot/trailer/{hold,unhold}.
            remember_trailer_call(raw_data)
            content_type = args.get("content_type")
            content_id = resolve_content_id(args.get("content_id"), None, self.search_result_mapping)
            if not content_type:
                if self.current_movie_id:
                    content_type, content_id = "movie", content_id or self.current_movie_id
                elif self.current_tv_id:
                    content_type, content_id = "tv", content_id or self.current_tv_id
                else:
                    return SwaigFunctionResult("Please select a movie or TV show first to see its videos.")
            else:
                content_id = content_id or (self.current_movie_id if content_type == "movie" else self.current_tv_id)
            if not content_id:
                return SwaigFunctionResult(f"Please select a {content_type} first to see its videos.")

            try:
                details = self.tmdb.get_movie_details(content_id) if content_type == "movie" else self.tmdb.get_tv_details(content_id)
            except Exception:
                logger.exception("get_videos failed")
                return SwaigFunctionResult("I couldn't fetch the videos. Please try again.")

            # Already ranked best-first (Trailer > Teaser > Clip > Featurette)
            # by TMDBClient._rank_videos, so a title with only a teaser still
            # plays something instead of reporting "no trailer".
            videos = details.get("videos", [])
            name = details.get("title", details.get("name"))
            if not videos:
                return SwaigFunctionResult(f"Unfortunately, no trailer or preview is available for {name}.")

            pick = videos[0]
            # Terse on purpose: hold stops NEW turns but not speech already in
            # flight, so anything said here lands over the film's opening.
            result = SwaigFunctionResult("Playing it now.")
            # call_id lets the browser refine/release the hold without
            # depending on which browser SDK exposes the call's id.
            result.swml_user_event({"type": "video_available", "data": {
                "video": pick, "all_videos": videos,
                "call_id": (raw_data or {}).get("call_id")}})
            # Hold with the result, not after a browser round trip, so it lands
            # before the model's next turn. The SWML hold action takes an int;
            # the REST calling.ai_hold behind /trailer/hold needs a string.
            result.hold(TRAILER_HOLD_DEFAULT)
            return result

        @self.tool(
            name="get_trending",
            description="Get trending movies for the day or week",
            parameters={"type": "object", "properties": {
                "time_window": {"type": "string", "enum": ["day", "week"]}},
                "required": []},
        )
        def get_trending(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            time_window = args.get("time_window", "week")
            try:
                results = self.tmdb.get_trending(time_window=time_window)
            except Exception:
                logger.exception("get_trending failed")
                return SwaigFunctionResult("I couldn't fetch trending movies. Please try again.")

            self.search_result_mapping = {
                i: {"id": m["id"], "title": m["title"], "year": m.get("release_date", "")[:4]}
                for i, m in enumerate(results["results"], 1)
            }
            lines = [f"{i}. id: {m['id']} title: '{m['title']}'" for i, m in enumerate(results["results"], 1)]
            result = SwaigFunctionResult(
                f"Here are this {time_window}'s trending movies:\n" + "\n".join(lines)
                + "\nThey're all displayed on your screen. Which one interests you?"
            )
            result.swml_user_event({"type": "trending_movies", "data": results})
            result.swml_change_step("browsing")
            return result

        @self.tool(
            name="get_trending_tv",
            description="Get trending TV shows for the day or week",
            parameters={"type": "object", "properties": {
                "time_window": {"type": "string", "enum": ["day", "week"]}},
                "required": []},
        )
        def get_trending_tv(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            time_window = args.get("time_window", "week")
            try:
                results = self.tmdb.get_trending_tv(time_window=time_window)
            except Exception:
                logger.exception("get_trending_tv failed")
                return SwaigFunctionResult("I couldn't fetch trending TV shows. Please try again.")

            self.search_result_mapping = {
                i: {"id": s["id"], "name": s["name"], "year": s.get("first_air_date", "")[:4]}
                for i, s in enumerate(results["results"], 1)
            }
            lines = [f"{i}. id: {s['id']} title: '{s['name']}'" for i, s in enumerate(results["results"], 1)]
            result = SwaigFunctionResult(
                f"Here are this {time_window}'s trending TV shows:\n" + "\n".join(lines)
                + "\nWhich one interests you?"
            )
            result.swml_user_event({"type": "trending_tv", "data": results})
            result.swml_change_step("browsing")
            return result

        @self.tool(
            name="get_now_playing",
            description="Get movies currently playing in theaters",
            parameters={"type": "object", "properties": {
                "region": {"type": "string", "description": "Country code, e.g. US", "default": "US"}},
                "required": []},
        )
        def get_now_playing(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            region = args.get("region", "US")
            try:
                results = self.tmdb.get_now_playing(region=region)
            except Exception:
                logger.exception("get_now_playing failed")
                return SwaigFunctionResult("I had trouble getting current theater listings. Please try again.")

            if not results["results"]:
                return SwaigFunctionResult("I couldn't find any movies currently playing in theaters.")

            self.search_result_mapping = {
                i: {"id": m["id"], "title": m["title"], "year": m.get("release_date", "")[:4]}
                for i, m in enumerate(results["results"], 1)
            }
            lines = [
                f"{i}. '{m['title']}' - Rating: {m['vote_average']:.1f}/10"
                for i, m in enumerate(results["results"], 1)
            ]
            result = SwaigFunctionResult(
                "Here are the movies currently playing in theaters:\n" + "\n".join(lines)
                + "\nWhich movie would you like to know more about?"
            )
            result.swml_user_event({"type": "now_playing", "data": results})
            result.swml_change_step("browsing")
            return result

        @self.tool(
            name="get_movies_by_genre",
            description="Browse movies by genre like action, comedy, horror, or drama",
            parameters={"type": "object", "properties": {
                "genre_name": {"type": "string", "description": "e.g. action, comedy, horror, drama"}},
                "required": ["genre_name"]},
        )
        def get_movies_by_genre(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            genre_name = (args.get("genre_name") or "").lower()
            if not genre_name:
                return SwaigFunctionResult("Please specify a genre like action, comedy, horror, or drama.")

            try:
                genres_data = self.tmdb.get_genres()
                genres = {g["name"].lower(): g["id"] for g in genres_data["genres"]}
                if genre_name not in genres:
                    available = ", ".join(list(genres.keys())[:12])
                    return SwaigFunctionResult(f"I don't recognize '{genre_name}'. Try genres like: {available}")
                results = self.tmdb.discover_by_genre([genres[genre_name]])
            except Exception:
                logger.exception("get_movies_by_genre failed")
                return SwaigFunctionResult("I couldn't fetch movies for that genre. Please try again.")

            self.search_result_mapping = {
                i: {"id": m["id"], "title": m["title"], "year": m.get("release_date", "")[:4]}
                for i, m in enumerate(results["results"], 1)
            }
            lines = [f"{i}. id: {m['id']} title: '{m['title']}'" for i, m in enumerate(results["results"], 1)]
            result = SwaigFunctionResult(
                f"Here are popular {genre_name} movies:\n" + "\n".join(lines)
                + "\nWhich movie would you like to explore?"
            )
            result.swml_user_event({"type": "genre_movies", "data": {"genre": genre_name.title(), "movies": results["results"]}})
            result.swml_change_step("browsing")
            return result

        @self.tool(
            name="discover_content",
            description="Discover movies or TV shows with filters like year, decade, genre, rating, or MPAA certification",
            parameters={"type": "object", "properties": {
                "content_type": {"type": "string", "description": "movie or tv", "enum": ["movie", "tv"]},
                "year": {"type": "integer", "description": "Specific release year"},
                "decade": {"type": "string", "description": "Decade, e.g. '1980s'"},
                "genre": {"type": "string", "description": "Genre name, e.g. action, comedy, horror"},
                "min_rating": {"type": "number", "description": "Minimum rating, 0-10"},
                "certification": {"type": "string", "description": "MPAA rating: G, PG, PG-13, R (movies only)"},
                "sort_by": {"type": "string", "description": "Sort order",
                            "enum": ["popularity", "rating", "release_date", "title"]}},
                "required": ["content_type"]},
        )
        def discover_content(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            content_type = args.get("content_type") or "movie"
            is_movie = content_type != "tv"

            filters = {}
            if args.get("year"):
                filters["year" if is_movie else "first_air_year"] = args["year"]
            elif args.get("decade"):
                try:
                    decade = int(str(args["decade"]).lower().replace("s", "").strip())
                except ValueError:
                    return SwaigFunctionResult(
                        "I didn't catch that decade. Try something like 'the 80s' or 'the 2000s'.")
                if is_movie:
                    filters["year_gte"], filters["year_lte"] = decade, decade + 9
                else:
                    filters["air_date_gte"] = f"{decade}-01-01"
                    filters["air_date_lte"] = f"{decade + 9}-12-31"

            if args.get("min_rating") is not None:
                filters["vote_average_gte"] = args["min_rating"]
            if args.get("certification") and is_movie:
                filters["certification"] = args["certification"]

            sort_map = {
                "popularity": "popularity.desc",
                "rating": "vote_average.desc",
                "release_date": "primary_release_date.desc" if is_movie else "first_air_date.desc",
                "title": "original_title.asc" if is_movie else "name.asc",
            }
            filters["sort_by"] = sort_map.get(args.get("sort_by"), "popularity.desc")

            try:
                if args.get("genre"):
                    genre_name = args["genre"].lower()
                    # Movie and TV genre ids are separate lists upstream.
                    genres_data = self.tmdb.get_genres() if is_movie else self.tmdb.get_tv_genres()
                    genres = {g["name"].lower(): g["id"] for g in genres_data["genres"]}
                    if genre_name not in genres:
                        available = ", ".join(list(genres.keys())[:12])
                        return SwaigFunctionResult(
                            f"I don't recognize '{genre_name}'. Try genres like: {available}")
                    filters["genre_ids"] = [genres[genre_name]]

                results = (self.tmdb.discover_movies_advanced(filters) if is_movie
                           else self.tmdb.discover_tv_advanced(filters))
            except Exception:
                logger.exception("discover_content failed")
                return SwaigFunctionResult("I couldn't search with those filters. Please try again.")

            items = results["results"]
            noun = "movies" if is_movie else "TV shows"
            if not items:
                return SwaigFunctionResult(
                    f"I couldn't find any {noun} matching those filters. Want to loosen them a little?")

            title_key = "title" if is_movie else "name"
            date_key = "release_date" if is_movie else "first_air_date"
            self.search_result_mapping = {
                i: {"id": m["id"], title_key: m[title_key], "year": (m.get(date_key) or "")[:4]}
                for i, m in enumerate(items, 1)
            }
            lines = [f"{i}. id: {m['id']} title: '{m[title_key]}'" for i, m in enumerate(items, 1)]

            described = []
            if args.get("year"):
                described.append(f"from {args['year']}")
            elif args.get("decade"):
                described.append(f"from the {args['decade']}")
            if args.get("genre"):
                described.append(args["genre"].lower())
            if args.get("min_rating") is not None:
                described.append(f"rated {args['min_rating']}+")
            if args.get("certification") and is_movie:
                described.append(f"rated {args['certification']}")
            filter_str = " ".join(described) if described else "matching your criteria"

            result = SwaigFunctionResult(
                f"Here are {noun} {filter_str}:\n" + "\n".join(lines)
                + "\nWhich one would you like to explore?"
            )
            result.swml_user_event({
                "type": "discover_results",
                "data": {"content_type": content_type, "filters": described, "items": items},
            })
            result.swml_change_step("browsing")
            return result

        @self.tool(name="add_to_watchlist", description="Add the current or specified movie to the user's watchlist",
                    parameters={"type": "object", "properties": {
                        "movie_id": {"type": "integer", "description": "Movie ID (uses current if omitted)"}},
                        "required": []})
        def add_to_watchlist(args, raw_data):
            if not self.tmdb:
                return self._tmdb_unavailable()
            movie_id = args.get("movie_id", self.current_movie_id)
            if not movie_id:
                return SwaigFunctionResult("Please select a movie to add to your watchlist.")
            if any(m["id"] == movie_id for m in self.watchlist):
                return SwaigFunctionResult("This movie is already in your watchlist.")

            try:
                details = self.tmdb.get_movie_details(movie_id)
            except Exception:
                logger.exception("add_to_watchlist failed")
                return SwaigFunctionResult("I couldn't add that movie to your watchlist. Please try again.")

            self.watchlist.append({"id": movie_id, "title": details["title"], "poster_path": details["poster_path"]})
            result = SwaigFunctionResult(
                f"I've added '{details['title']}' to your watchlist. You now have {len(self.watchlist)} movies saved."
            )
            result.swml_user_event({"type": "watchlist_updated", "data": {"watchlist": self.watchlist}})
            return result

        @self.tool(name="clear_display", description="Clear the current display for a new search",
                    parameters={"type": "object", "properties": {}, "required": []})
        def clear_display(args, raw_data):
            self.current_search_results = []
            self.current_movie_id = None
            self.current_person_id = None
            self.current_tv_id = None

            result = SwaigFunctionResult("I've cleared the display. What would you like to search for next?")
            result.swml_user_event({"type": "clear_display", "data": {"background_image": self.media_url("apps/cinebot/background.png")}})
            result.swml_change_step("greeting")
            return result

    # ------------------------------------------------------------------ #

    def _session(self) -> dict:
        """State for the call being served, created on first use. Outside a
        tool call the id is None and that bucket is shared; no HTTP route
        exposes it."""
        call_id = _CURRENT_CALL_ID.get()
        now = time.time()
        with self._sessions_lock:
            if len(self._sessions) > _SESSION_MAX or (
                    self._sessions_seen
                    and now - min(self._sessions_seen.values()) > _SESSION_TTL):
                for known, seen in list(self._sessions_seen.items()):
                    if now - seen > _SESSION_TTL:
                        self._sessions.pop(known, None)
                        self._sessions_seen.pop(known, None)
            session = self._sessions.get(call_id)
            if session is None:
                session = {n: factory() for n, factory in SESSION_DEFAULTS.items()}
                self._sessions[call_id] = session
            self._sessions_seen[call_id] = now
        return session

    def on_function_call(self, name, args, raw_data=None):
        """Bind the call id for one tool call; every SWAIG tool is dispatched
        through here, so the handlers' self.<attr> reads stay unchanged."""
        token = _CURRENT_CALL_ID.set((raw_data or {}).get("call_id"))
        try:
            return super().on_function_call(name, args, raw_data)
        finally:
            _CURRENT_CALL_ID.reset(token)

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        self.set_param("video_idle_file", self.media_url("apps/cinebot/cinebot_idle.mp4"))
        self.set_param("video_talking_file", self.media_url("apps/cinebot/cinebot_talking.mp4"))
        self.set_param("initial_background", self.media_url("apps/cinebot/background.png"))
        # The trailer hold would otherwise play the platform's default hold
        # music over the film; hold_music takes a URL, so point it at silence.
        self.set_param("hold_music", self.media_url("apps/cinebot/silence.mp3"))
        return super().on_swml_request(request_data, callback_path, request)


def _install_session_properties(cls, names):
    def make(name):
        def getter(self):
            return self._session()[name]

        def setter(self, value):
            self._session()[name] = value

        return property(getter, setter, doc=f"Per-call {name} (see CinebotAgent._session)")

    for name in names:
        setattr(cls, name, make(name))


_install_session_properties(CinebotAgent, SESSION_DEFAULTS)
