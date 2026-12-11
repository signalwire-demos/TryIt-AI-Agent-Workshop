"""signalwire-demos/cinebot fixes through ab76214, ported.

- ab76214: get_videos checks the caller's own last turn (call_log, via
  swaig_post_conversation) and refuses to play -- and hold the agent for -- a
  trailer nobody asked for.
- ab76214: content_id=1 from the model is a result position, not a TMDB id;
  resolve it against the caller's last results instead of GET /movie/1.
- ab76214: the trailer iframe carries enablejsapi/origin so YT.Player
  completes its handshake, refines the hold once per trailer, and delegates
  autoplay with allow=.

Already in place before this port, pinned here so they stay that way:
- ab76214's video ranking (tests/test_cinebot_trailers.py covers it).
- ab76214's year-filter fix: our search_movie never parsed a year out of the
  query, so "Blade Runner 2049" and "1917" already reach TMDB intact.

Deliberately not ported: 1281ca8's /api/version build footer and 8d1e85b's
theme picker (see docs/upstream_ports.json).
"""
import json
import pathlib

from experiences.cinebot import agent as cinebot_mod
from experiences.cinebot.tmdb_client import TMDBClient
from experiences.registry import get

UI = pathlib.Path(__file__).resolve().parent.parent / "web" / "apps" / "cinebot"


def _agent():
    a = get("cinebot")["agent_factory"]()
    a.tmdb = TMDBClient(api_key="k")
    return a


def _raw(call_id, said=None):
    raw = {"call_id": call_id}
    if said is not None:
        raw["call_log"] = [
            {"role": "system", "content": "You are CineBot"},
            {"role": "user", "content": "find me Colony"},
            {"role": "assistant", "content": "I found two. Which one?"},
            {"role": "user", "content": said},
        ]
    return raw


def _fake_details(monkeypatch, seen=None):
    def fake(self, mid, language="en-US"):
        if seen is not None:
            seen.append(mid)
        return {"title": "Colony", "videos": [
            {"key": "t1", "type": "Trailer", "site": "YouTube"},
            {"key": "t2", "type": "Trailer", "site": "YouTube"}]}
    monkeypatch.setattr(TMDBClient, "get_movie_details", fake)


def _get_videos(a, raw, args=None):
    args = {"content_type": "movie", "content_id": 1180441} if args is None else args
    return a.on_function_call("get_videos", args, raw).to_dict()


# --- unprompted playback ---------------------------------------------------

def test_get_videos_refuses_when_the_caller_did_not_ask(monkeypatch):
    a = _agent()
    _fake_details(monkeypatch)
    out = _get_videos(a, _raw("call-unasked", "the first one"))
    assert out["response"].startswith("Do not play a video now")
    assert "hold" not in json.dumps(out.get("action", []))
    assert "video_available" not in json.dumps(out.get("action", []))
    # Not authorized to drive /api/cinebot/trailer/hold either.
    assert not cinebot_mod.trailer_call_known("call-unasked")


def test_get_videos_plays_the_top_trailer_when_asked(monkeypatch):
    a = _agent()
    _fake_details(monkeypatch)
    for said in ("play the trailer", "Can I see a preview?", "roll it",
                 "let's watch it", "show me the clip"):
        out = _get_videos(a, _raw("call-asked", said))
        assert out["response"] == "Playing it now.", said
        assert '"key": "t1"' in json.dumps(out["action"])
        assert [act["hold"] for act in out["action"] if "hold" in act] == [
            cinebot_mod.TRAILER_HOLD_DEFAULT]


def test_get_videos_without_a_transcript_still_plays(monkeypatch):
    # No call_log means no evidence either way; refusing would break playback
    # wherever swaig_post_conversation is off.
    a = _agent()
    _fake_details(monkeypatch)
    assert _get_videos(a, {"call_id": "call-nolog"})["response"] == "Playing it now."


def test_caller_last_utterance_reads_only_the_callers_turn():
    log = {"call_log": [{"role": "user", "content": "the trailer please"},
                        {"role": "assistant", "content": "Here is the trailer"}]}
    assert cinebot_mod.caller_last_utterance(log) == "the trailer please"
    assert cinebot_mod.caller_last_utterance({"call_log": "junk"}) is None
    assert cinebot_mod.caller_last_utterance(None) is None
    assert not cinebot_mod.caller_asked_for_video(
        {"call_log": [{"role": "user", "content": "tell me about the cast"}]})


def test_transcript_is_posted_and_the_model_is_told_to_wait():
    a = _agent()
    a.on_swml_request({"call": {"call_id": "c-1"}}, "/agents/cinebot")
    swml = a._render_swml()
    swml = json.loads(swml) if isinstance(swml, str) else swml
    ai = next(v["ai"] for v in swml["sections"]["main"] if "ai" in v)
    assert ai["params"]["swaig_post_conversation"] is True
    prompt = json.dumps(ai["prompt"])
    assert "wait to be asked before playing anything" in prompt
    assert "Offer relevant options" not in prompt
    fn = next(f for f in ai["SWAIG"]["functions"] if f["function"] == "get_videos")
    assert "ONLY call this when the caller has explicitly asked" in fn["description"]


# --- content_id given as a result position --------------------------------

def test_content_id_that_is_a_result_position_resolves_to_the_tmdb_id(monkeypatch):
    a = _agent()
    seen = []
    _fake_details(monkeypatch, seen)
    tok = cinebot_mod._CURRENT_CALL_ID.set("call-pos")
    a.search_result_mapping = {1: {"id": 1180441, "title": "Colony"},
                               2: {"id": 331113, "title": "Colony"}}
    cinebot_mod._CURRENT_CALL_ID.reset(tok)
    out = _get_videos(a, _raw("call-pos", "play the trailer for the second one"),
                      {"content_type": "movie", "content_id": 2})
    assert out["response"] == "Playing it now."
    assert seen == [331113]


def test_real_ids_and_positions_outside_the_results_pass_through():
    mapping = {1: {"id": 1180441}, 2: {"id": 331113}}
    assert cinebot_mod.resolve_content_id(1180441, None, mapping) == 1180441
    assert cinebot_mod.resolve_content_id(7, None, mapping) == 7       # not a live position
    assert cinebot_mod.resolve_content_id(1, None, {}) == 1            # no results to resolve against
    assert cinebot_mod.resolve_content_id(None, 99, mapping) == 99
    assert cinebot_mod.resolve_content_id("abc", 99, mapping) == 99
    assert cinebot_mod.resolve_content_id("2", None, mapping) == 331113


def test_cast_and_similar_resolve_positions_too(monkeypatch):
    a = _agent()
    seen = []

    def details(self, mid, language="en-US"):
        seen.append(("details", mid))
        return {"title": "Colony", "cast": [], "crew": []}

    def recs(self, cid, ctype):
        seen.append(("recs", cid))
        return {"results": []}

    monkeypatch.setattr(TMDBClient, "get_movie_details", details)
    monkeypatch.setattr(TMDBClient, "get_recommendations", recs)
    tok = cinebot_mod._CURRENT_CALL_ID.set("call-cs")
    a.search_result_mapping = {1: {"id": 1180441, "title": "Colony"}}
    cinebot_mod._CURRENT_CALL_ID.reset(tok)
    a.on_function_call("get_cast_crew", {"content_type": "movie", "content_id": 1}, {"call_id": "call-cs"})
    a.on_function_call("get_similar_content", {"content_type": "movie", "content_id": 1}, {"call_id": "call-cs"})
    assert seen == [("details", 1180441), ("recs", 1180441)]


# --- year in the title (already correct here; pinned) ----------------------

def test_numbers_in_a_title_reach_tmdb_intact(monkeypatch):
    queries = []

    def fake_get(self, path, **params):
        queries.append(params.get("query"))
        return {"results": []}

    monkeypatch.setattr(TMDBClient, "_get", fake_get)
    a = _agent()
    for title in ("Blade Runner 2049", "1917", "2001: A Space Odyssey"):
        a.on_function_call("search_movie", {"query": title}, {"call_id": "call-y"})
    assert queries == ["Blade Runner 2049", "1917", "2001: A Space Odyssey"]


# --- UI --------------------------------------------------------------------

def test_trailer_player_handshake_and_single_refine():
    js = (UI / "app.js").read_text()
    html = (UI / "index.html").read_text()
    assert "enablejsapi: 1" in js and "origin: window.location.origin" in js
    assert "if (trailerRefined) return;" in js
    assert js.count("trailerRefined = false") >= 2      # reset on release and per trailer
    assert 'allow="autoplay; encrypted-media; fullscreen"' in html


def test_build_footer_not_ported():
    html = (UI / "index.html").read_text()
    js = (UI / "app.js").read_text()
    css = (UI / "styles.css").read_text()
    for text in (html, js, css):
        assert "api/version" not in text
        assert "buildFooter" not in text and "buildCommit" not in text and "build-footer" not in text


def test_theme_picker_defaults_to_the_original_look():
    """8d1e85b ported: Old Hollywood (the base stylesheet, i.e. how this demo
    always looked) is the default; Streaming is opt-in and remembered."""
    import re
    html = (UI / "index.html").read_text()
    js = (UI / "app.js").read_text()
    css = (UI / "styles.css").read_text()
    # Pre-paint script runs before the stylesheet and defaults to hollywood.
    head = html[:html.index('<link rel="stylesheet" href="styles.css">')]
    assert "localStorage.getItem('cinebotTheme') || 'hollywood'" in head
    opts = re.findall(r'<option value="([^"]+)"', html)
    assert opts[0] == "hollywood" and set(opts) == {"hollywood", "modern"}
    # Every Streaming rule is scoped, so the default renders as before.
    assert 'html[data-theme="modern"]' in css
    assert 'html[data-theme="hollywood"]' not in css
    assert "localStorage.setItem('cinebotTheme', t)" in js
    # Nothing is stored until the visitor picks.
    assert js.count("localStorage.setItem('cinebotTheme'") == 1
