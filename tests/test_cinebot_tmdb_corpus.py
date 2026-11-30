"""Cinebot against a corpus of tricky TMDB titles, end to end.

A title like "Colony" must still play a trailer. Keeping the first few YouTube
videos of any type and only then filtering to Trailer, or asking TMDB for
en-US videos only, each looks reasonable in isolation and fails on a real
title's real payload. tests/test_cinebot_trailers.py pins the ranking rules
on minimal dicts. This file drives the agent's actual SWAIG handlers (through on_function_call, so
per-call state is bound exactly as on a live call) over payloads in TMDB v3's
recorded shape, tests/fixtures/tmdb/, and asserts what the caller sees and
hears.

The fake _get also behaves like TMDB where it matters: appended videos are
filtered by include_video_language (or, without it, by `language`), so a
regression back to "en-US only" empties the foreign-language fixtures here
exactly as it would in production. TMDB itself is not reachable from CI; see
scripts/tmdb_live_check.py and test_tmdb_live_check_script for the real API.
"""
import copy
import itertools
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from experiences.cinebot.tmdb_client import TMDBClient, TMDBRequestError
from experiences.registry import get

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "tmdb"
INDEX = json.loads((FIXTURES / "index.json").read_text())
_call_ids = itertools.count(1)


def _load(name):
    return json.loads((FIXTURES / name).read_text())


def _tmdb_video_filter(videos, params):
    """What TMDB does to appended videos: include_video_language is a
    comma list where 'null' means untagged; without it, `language`'s
    primary subtag filters."""
    langs = params.get("include_video_language")
    if langs:
        allowed = set(langs.split(","))
        return [v for v in videos if (v.get("iso_639_1") or "null") in allowed]
    primary = (params.get("language") or "en-US").split("-")[0]
    return [v for v in videos if v.get("iso_639_1") == primary]


class FakeTMDB:
    def __init__(self):
        self.requests = []
        self.misses = []

    def __call__(self, client, path, **params):
        self.requests.append((path, params))
        m = re.fullmatch(r"/(movie|tv)/(\d+)(/videos|/watch/providers)?", path)
        if m:
            kind, id_, sub = m.groups()
            if sub == "/watch/providers":
                return {"id": int(id_), "results": {}}
            name = f"{kind}_{id_}.json"
            if not (FIXTURES / name).exists():
                return self._miss(path, params)
            data = copy.deepcopy(_load(name))
            videos = _tmdb_video_filter(data["videos"]["results"], params)
            if sub == "/videos":
                return {"id": data["id"], "results": videos}
            data["videos"]["results"] = videos
            return data
        key = f"{path}?query={params.get('query', '')}"
        if key in INDEX:
            return _load(INDEX[key])
        return self._miss(path, params)

    def _miss(self, path, params):
        self.misses.append((path, params))
        raise TMDBRequestError(f"no fixture for {path}")


@pytest.fixture
def tmdb(monkeypatch):
    fake = FakeTMDB()
    monkeypatch.setattr(TMDBClient, "_get", lambda self, path, **p: fake(self, path, **p))
    yield fake
    assert not fake.misses, f"requests with no fixture: {fake.misses}"


@pytest.fixture
def agent(tmdb):
    a = get("cinebot")["agent_factory"]()
    a.tmdb = TMDBClient(api_key="k")
    return a


@pytest.fixture
def call_id():
    return f"corpus-call-{next(_call_ids)}"


def _run(agent, call_id, name, args):
    out = agent.on_function_call(name, args, {"call_id": call_id})
    d = out.to_dict()
    return d["response"], d.get("action", [])


def _events(actions):
    """The user_event payloads the browser receives."""
    found = []
    for a in actions:
        for verb in (a.get("SWML") or {}).get("sections", {}).get("main", []):
            if "user_event" in verb:
                found.append(verb["user_event"]["event"])
    return found


def _played(actions):
    ev = [e for e in _events(actions) if e.get("type") == "video_available"]
    return ev[0]["data"]["video"] if ev else None


def _assert_sane(text):
    """No template holes spoken aloud."""
    for bad in ("None", "  ", "a  ", "0 hours", "0.0 out of 10", "()", "''",
                "unknown year", "{", "}", "season(s)"):
        assert bad not in text, f"{bad!r} spoken in: {text}"


# --- video selection --------------------------------------------------------

# (movie_id, expected YouTube key or None when nothing is playable)
PLAY_CASES = {
    "colony_trailer_after_six_clips": (1180441, "tRaIlErCoLoNy"),
    "colony_2016_unofficial_trailer": (331113, "oLdCoLoNyTrl"),
    "foreign_only_native_language_videos": (227306, "mLtRaIlEr01"),
    "teaser_only": (1003596, "tEaSeRdOoMs"),
    "unicode_title_english_trailer": (194, "eNtRaIlErAm"),
    "punctuation_title": (10681, "wAlLeTrAiLr"),
    "non_youtube_only": (550901, None),
    "no_videos": (612001, None),
    "missing_optional_fields": (990001, None),
}


@pytest.mark.parametrize("movie_id,expected", PLAY_CASES.values(), ids=PLAY_CASES.keys())
def test_details_then_play(agent, call_id, movie_id, expected):
    fixture = _load(f"movie_{movie_id}.json")
    title = fixture["title"]

    said, actions = _run(agent, call_id, "get_movie_details", {"movie_id": movie_id})
    _assert_sane(said)
    assert said.startswith(f"Here's {title}"), said
    details = next(e for e in _events(actions) if e["type"] == "movie_details")["data"]
    assert details["title"] == title

    # The details reply offers a trailer only when get_videos will play one,
    # and a preview only when what it will play isn't a trailer.
    if expected is None:
        assert "trailer" not in said and "preview" not in said, said
    else:
        best = details["videos"][0]
        assert best["key"] == expected
        offer = "play the trailer" if best["type"] == "Trailer" else "play a preview"
        assert offer in said, said

    # "Play it" with no args relies on the per-call selection bound above.
    said, actions = _run(agent, call_id, "get_videos", {})
    video = _played(actions)
    if expected is None:
        assert video is None
        assert said == f"Unfortunately, no trailer or preview is available for {title}."
        assert not any("hold" in a for a in actions)
    else:
        assert video and video["key"] == expected and video["site"] == "YouTube"
        assert said == "Playing it now."
        assert any("hold" in a for a in actions), actions


def test_foreign_title_needs_its_own_language(agent, call_id, tmdb):
    """Drishyam's only videos are tagged Malayalam. The en,null request finds
    none, so the client must widen to the title's original_language."""
    _run(agent, call_id, "get_videos", {"content_type": "movie", "content_id": 227306})
    langs = [p.get("include_video_language") for path, p in tmdb.requests
             if path.startswith("/movie/227306")]
    assert langs == ["en,null", "ml,en,null"], tmdb.requests


def test_english_hit_costs_one_request(agent, call_id, tmdb):
    # The widening is a fallback, not a second round trip for every title.
    _run(agent, call_id, "get_videos", {"content_type": "movie", "content_id": 1180441})
    assert [p for p, _ in tmdb.requests] == ["/movie/1180441"]


def test_videos_follow_the_selected_title_per_call(agent, tmdb):
    # Two callers pick different titles; "play it" plays each caller's own.
    _run(agent, "caller-a", "get_movie_details", {"movie_id": 1180441})
    _run(agent, "caller-b", "get_movie_details", {"movie_id": 10681})
    assert _played(_run(agent, "caller-a", "get_videos", {})[1])["key"] == "tRaIlErCoLoNy"
    assert _played(_run(agent, "caller-b", "get_videos", {})[1])["key"] == "wAlLeTrAiLr"


# --- search and disambiguation ----------------------------------------------

def test_two_colonys_both_surface_with_years_and_pick_by_position(agent, call_id):
    said, actions = _run(agent, call_id, "search_movie", {"query": "Colony"})
    assert "2 movies" in said
    assert "'Colony' (2024)" in said and "'Colony' (2016)" in said
    ids = [r["id"] for r in _events(actions)[0]["data"]["results"]]
    assert ids == [1180441, 331113]

    # "The second one" resolves to the 2016 film, not the first Colony.
    said, _ = _run(agent, call_id, "get_movie_details", {"search_position": 2})
    assert said.startswith("Here's Colony from 2016"), said
    _, actions = _run(agent, call_id, "get_videos", {})
    assert _played(actions)["key"] == "oLdCoLoNyTrl"


def test_multi_search_colony_mixes_movies_tv_and_people(agent, call_id):
    said, actions = _run(agent, call_id, "multi_search", {"query": "Colony"})
    assert "4 results" in said
    assert "TV: id 62858 'Colony' (2016)" in said
    assert "Movie: id 1180441 'Colony' (2024)" in said
    assert "Movie: id 331113 'Colony' (2016)" in said
    assert "Person: id 4400001 Colony Hart" in said


def test_tv_show_details_and_trailer(agent, call_id):
    said, _ = _run(agent, call_id, "search_tv", {"query": "Colony"})
    assert "'Colony' (2016)" in said
    said, actions = _run(agent, call_id, "get_tv_details", {"search_position": 1})
    _assert_sane(said)
    assert said.startswith("Here's Colony which premiered in 2016. "
                           "It's a Drama, Sci-Fi & Fantasy series with 3 seasons and 36 episodes.")
    details = next(e for e in _events(actions) if e["type"] == "tv_details")["data"]
    assert details["content_rating"] == "TV-14"
    assert [s["season_number"] for s in details["seasons"]] == [1, 2, 3]
    assert details["seasons"][1]["poster_path"] == ""        # null poster tolerated

    said, actions = _run(agent, call_id, "get_videos", {})
    assert said == "Playing it now."
    assert _played(actions)["key"] == "tVtRlCoLoNy1"         # trailer beats featurette


def test_unicode_queries_round_trip(agent, call_id):
    said, _ = _run(agent, call_id, "search_movie", {"query": "Amélie"})
    assert "'Amélie' (2001)" in said
    said, _ = _run(agent, call_id, "get_movie_details", {"search_position": 1})
    assert "\"She'll change your life.\"" in said
    assert "2 hours and 2 minutes" in said
    said, _ = _run(agent, call_id, "multi_search", {"query": "WALL·E"})
    assert "'WALL·E' (2008)" in said


def test_missing_fields_search_and_details_do_not_crash(agent, call_id):
    said, actions = _run(agent, call_id, "search_movie", {"query": "Untitled Basement Project"})
    assert "(unknown year)" in said                     # a search listing may say so
    hit = _events(actions)[0]["data"]["results"][0]
    assert hit["poster_path"] == "" and hit["release_date"] == ""
    said, actions = _run(agent, call_id, "get_movie_details", {"search_position": 1})
    _assert_sane(said)
    assert said == ("Here's Untitled Basement Project. You can ask me about the "
                    "cast, find similar movies.")
    details = next(e for e in _events(actions) if e["type"] == "movie_details")["data"]
    assert details["poster_path"] == "" and details["runtime"] == 0
    assert details["genres"] == [] and details["cast"] == [] and details["crew"] == []
    said, _ = _run(agent, call_id, "get_cast_crew", {})
    assert said.startswith("Here's the cast for Untitled Basement Project.")


def test_teaser_only_details_do_not_promise_a_trailer(agent, call_id):
    said, _ = _run(agent, call_id, "get_movie_details", {"movie_id": 1003596})
    assert "play a preview" in said and "trailer" not in said
    assert "Rated" not in said                          # 0 votes: no rating spoken


def test_no_results_is_said_plainly(agent, call_id):
    said, _ = _run(agent, call_id, "search_movie", {"query": "Zzqxv Nonexistent"})
    assert said == "I couldn't find any movies matching 'Zzqxv Nonexistent'."


def test_unknown_title_id_is_a_spoken_error_not_an_exception(agent, call_id, tmdb):
    said, _ = _run(agent, call_id, "get_videos", {"content_type": "movie", "content_id": 404404})
    assert said == "I couldn't fetch the videos. Please try again."
    tmdb.misses.clear()      # expected miss; the fixture teardown checks the rest


# --- the live check ----------------------------------------------------------

@pytest.mark.skipif(not os.getenv("TMDB_API_KEY"),
                    reason="TMDB_API_KEY not set; the live TMDB check needs the real API")
def test_tmdb_live_check_script():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "tmdb_live_check.py")],
                       capture_output=True, text=True, timeout=180, cwd=ROOT)
    assert r.returncode == 0, r.stdout + r.stderr


def test_tmdb_live_check_skips_cleanly_without_a_key():
    env = {k: v for k, v in os.environ.items() if k != "TMDB_API_KEY"}
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "tmdb_live_check.py")],
                       capture_output=True, text=True, timeout=60, cwd=ROOT, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "TMDB_API_KEY" in r.stdout
