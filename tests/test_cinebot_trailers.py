"""Cinebot must play something when a title has any YouTube video.

"Play the trailer" must find something for a title like Colony. Keeping only
the first 3 YouTube videos of any type and then only type == "Trailer" would
report "no trailer" for a trailer listed after three clips, or for a
teaser-only title. Filtering videos to en-US with no include_video_language
would empty foreign titles.
"""
from experiences.cinebot.tmdb_client import TMDBClient
from experiences.registry import get


def _yt(key, type_, official=True, lang="en", size=1080):
    return {"key": key, "name": key, "type": type_, "site": "YouTube",
            "official": official, "iso_639_1": lang, "size": size}


def _movie(videos):
    return {"id": 42, "title": "Colony", "videos": {"results": videos}}


def _patch(monkeypatch, info, seen=None):
    def fake_get(self, path, **params):
        if seen is not None:
            seen.update(params)
        return info
    monkeypatch.setattr(TMDBClient, "_get", fake_get)


def test_trailer_after_three_clips_is_kept_and_ranked_first(monkeypatch):
    _patch(monkeypatch, _movie([_yt("c1", "Clip"), _yt("c2", "Clip"),
                                _yt("f1", "Featurette"), _yt("t1", "Trailer")]))
    vids = TMDBClient(api_key="k").get_movie_details(42)["videos"]
    assert vids[0]["key"] == "t1"


def test_official_english_trailer_beats_others(monkeypatch):
    _patch(monkeypatch, _movie([_yt("fan", "Trailer", official=False),
                                _yt("de", "Trailer", lang="de"),
                                _yt("tz", "Teaser"),
                                _yt("en", "Trailer")]))
    vids = TMDBClient(api_key="k").get_movie_details(42)["videos"]
    assert [v["key"] for v in vids[:2]] == ["en", "de"]


def test_non_youtube_and_keyless_videos_are_dropped(monkeypatch):
    _patch(monkeypatch, _movie([{"key": "v", "type": "Trailer", "site": "Vimeo"},
                                {"type": "Trailer", "site": "YouTube"}]))
    assert TMDBClient(api_key="k").get_movie_details(42)["videos"] == []


def test_video_language_widened_beyond_en_us(monkeypatch):
    seen = {}
    _patch(monkeypatch, _movie([]), seen)
    TMDBClient(api_key="k").get_movie_details(42)
    assert seen["include_video_language"] == "en,null"
    seen.clear()
    _patch(monkeypatch, {"id": 7, "name": "Colony", "videos": {"results": []}}, seen)
    try:
        TMDBClient(api_key="k").get_tv_details(7, language="es-MX")
    except Exception:
        pass  # sparse fake payload; only the request params matter here
    assert seen["include_video_language"] == "es,en,null"


def _get_videos(monkeypatch, videos):
    agent = get("cinebot")["agent_factory"]()
    agent.tmdb = TMDBClient(api_key="k")
    monkeypatch.setattr(TMDBClient, "get_movie_details",
                        lambda self, mid, language="en-US": {"title": "Colony", "videos": videos})
    fns = agent._tool_registry.get_all_functions()
    return fns["get_videos"].handler({"content_type": "movie", "content_id": 42}, {}).to_dict()


def test_teaser_only_title_still_plays(monkeypatch):
    out = _get_videos(monkeypatch, [{"key": "tz", "type": "Teaser", "site": "YouTube"}])
    assert out["response"] == "Playing it now."
    assert "tz" in str(out["action"])


def test_no_videos_says_so(monkeypatch):
    out = _get_videos(monkeypatch, [])
    assert "no trailer or preview is available for Colony" in out["response"]
    assert "video_available" not in str(out.get("action", ""))
