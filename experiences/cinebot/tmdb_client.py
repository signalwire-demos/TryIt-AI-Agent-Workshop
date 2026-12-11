"""Minimal TMDB REST client for the Cinebot showcase port.

Ported from signalwire-demos/cinebot/tmdb_client.py, rewritten against plain
`requests` calls to the TMDB v3 REST API instead of the `tmdbsimple` package
(not a showcase dependency) and with the optional Redis cache dropped (the
showcase has no Redis service). Method names and returned dict shapes match
the original closely enough that experiences/cinebot/agent.py's tool
handlers are unchanged.
"""
import api_budget
import logging
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

_BASE_URL = "https://api.themoviedb.org/3"
_IMAGE_BASE = "https://image.tmdb.org/t/p/"


class TMDBRequestError(Exception):
    """Raised for any failed TMDB call. Message is scrubbed of the request
    URL/query string on purpose -- callers (and their logger.exception
    calls) must never be able to leak the API key into logs."""


class TMDBClient:
    def __init__(self, api_key: Optional[str] = None, redis_url: Optional[str] = None):
        # redis_url is accepted for interface compatibility with the source
        # demo but intentionally unused -- the showcase has no cache layer.
        self.api_key = api_key
        self.base_url = _BASE_URL
        self.image_base = _IMAGE_BASE

    def _get(self, path: str, **params) -> Dict[str, Any]:
        # TMDB v4 read access tokens are JWTs (three dot-separated segments)
        # and go in an Authorization header, never the query string. A v3
        # key has no safe header form, so it must be a query param -- but
        # requests.HTTPError's message embeds the full request URL
        # (?api_key=...), and resp.url/e.response.url do too, so neither may
        # ever reach a log line or an exception message raised from here.
        headers = {}
        query = dict(params)
        if self.api_key and self.api_key.count(".") == 2:
            headers["Authorization"] = f"Bearer {self.api_key}"
        else:
            query["api_key"] = self.api_key

        if not api_budget.allow("tmdb"):
            raise TMDBRequestError(f"TMDB request refused: {path} (hourly budget spent)")
        try:
            resp = requests.get(f"{self.base_url}{path}", params=query, headers=headers, timeout=10)
            resp.raise_for_status()
        except requests.exceptions.RequestException as e:
            status = getattr(getattr(e, "response", None), "status_code", "unknown")
            # `from None` suppresses Python's implicit exception chaining --
            # without it, traceback formatting (e.g. logger.exception) would
            # still render the original HTTPError's str(), key and all.
            raise TMDBRequestError(f"TMDB request failed: {path} (status {status})") from None
        return resp.json()

    def get_poster_url(self, path: str, size: str = "w500") -> str:
        if not path:
            return ""
        return f"{self.image_base}{size}{path}"

    def get_profile_url(self, path: str, size: str = "w185") -> str:
        if not path:
            return ""
        return f"{self.image_base}{size}{path}"

    # ---------------------------------------------------------------- movies
    def search_movie(self, query: str, page: int = 1, language: str = "en-US") -> Dict[str, Any]:
        data = self._get("/search/movie", query=query, page=page, language=language)
        results = data.get("results", [])
        return {
            "results": [
                {
                    "id": m["id"],
                    "title": m["title"],
                    "release_date": m.get("release_date", ""),
                    "overview": m.get("overview", ""),
                    "poster_path": self.get_poster_url(m.get("poster_path", "")),
                    "vote_average": m.get("vote_average", 0),
                    "popularity": m.get("popularity", 0),
                }
                for m in results[:10]
            ],
            "total_results": data.get("total_results", len(results)),
        }

    # TMDB lists a title's videos in no useful order, and `language` filters
    # them too: a foreign-language title often has no en-US video at all.
    # Rank so the best playable clip comes first instead of truncating first
    # and filtering to type == "Trailer" after (which lost Colony's trailer).
    _VIDEO_TYPE_RANK = {"Trailer": 0, "Teaser": 1, "Clip": 2, "Featurette": 3}

    @staticmethod
    def _video_languages(language: str) -> str:
        """include_video_language value: the caller's language, then English,
        then videos with no language set."""
        primary = (language or "en").split("-")[0].lower()
        return ",".join(dict.fromkeys([primary, "en", "null"]))

    @classmethod
    def _rank_videos(cls, results, limit: int = 5):
        vids = [v for v in results or [] if v.get("site") == "YouTube" and v.get("key")]
        vids.sort(key=lambda v: (
            cls._VIDEO_TYPE_RANK.get(v.get("type"), 9),
            not v.get("official", False),
            v.get("iso_639_1") not in ("en", None),
            -(v.get("size") or 0),
        ))
        return [
            {
                "key": v["key"],
                "name": v.get("name", ""),
                "type": v.get("type", ""),
                "site": v["site"],
                "size": v.get("size", 720),
                "official": v.get("official", False),
                "published_at": v.get("published_at", ""),
                "language": v.get("iso_639_1", ""),
            }
            for v in vids[:limit]
        ]

    def _playable_videos(self, kind: str, content_id: int, info: Dict[str, Any],
                         language: str):
        """Ranked videos for a details payload, widened to the title's own
        language when the caller's language (plus English) found none.

        include_video_language still filters: a Malayalam or Korean film whose
        only trailer is tagged in its own language comes back with no videos
        at all for an en-US caller, and "no trailer" is exactly the Colony
        symptom from 2026-09-22 by another route. The title's
        original_language is only known once the details arrive, so the
        widening is a second, videos-only request -- made only when the first
        found nothing playable, so the common case stays one round trip.
        """
        ranked = self._rank_videos(info.get("videos", {}).get("results", []))
        if ranked:
            return ranked
        original = (info.get("original_language") or "").lower()
        if not original or original in self._video_languages(language).split(","):
            return ranked
        try:
            data = self._get(f"/{kind}/{content_id}/videos", language=original,
                             include_video_language=f"{original},en,null")
        except TMDBRequestError:
            return ranked
        return self._rank_videos(data.get("results", []))

    def get_movie_details(self, movie_id: int, language: str = "en-US") -> Dict[str, Any]:
        info = self._get(
            f"/movie/{movie_id}",
            append_to_response="credits,videos,similar,images,release_dates",
            language=language,
            include_video_language=self._video_languages(language),
        )
        details = {
            "id": info["id"],
            "title": info["title"],
            "tagline": info.get("tagline", ""),
            "overview": info.get("overview", ""),
            "release_date": info.get("release_date", ""),
            "runtime": info.get("runtime") or 0,
            "genres": [g["name"] for g in info.get("genres", [])],
            "vote_average": info.get("vote_average", 0),
            "vote_count": info.get("vote_count", 0),
            "budget": info.get("budget", 0),
            "revenue": info.get("revenue", 0),
            "poster_path": self.get_poster_url(info.get("poster_path", "")),
            "backdrop_path": self.get_poster_url(info.get("backdrop_path", ""), "w1280"),
            "homepage": info.get("homepage", ""),
            "imdb_id": info.get("imdb_id", ""),
            "status": info.get("status", ""),
            "production_companies": [c["name"] for c in info.get("production_companies", [])[:3]],
            "content_rating": "NR",
        }
        for country in info.get("release_dates", {}).get("results", []):
            if country["iso_3166_1"] == "US":
                for release in country.get("release_dates", []):
                    if release.get("certification"):
                        details["content_rating"] = release["certification"]
                        break
                break

        credits = info.get("credits", {})
        details["cast"] = [
            {
                "id": p["id"],
                "name": p["name"],
                "character": p.get("character", ""),
                "profile_path": self.get_profile_url(p.get("profile_path", "")),
                "order": p.get("order", 999),
            }
            for p in credits.get("cast", [])[:10]
        ]
        details["crew"] = [
            {
                "id": p["id"],
                "name": p["name"],
                "job": p["job"],
                "department": p["department"],
                "profile_path": self.get_profile_url(p.get("profile_path", "")),
            }
            for p in credits.get("crew", [])
            if p["job"] in ("Director", "Producer", "Screenplay", "Writer")
        ][:5]

        details["videos"] = self._playable_videos("movie", movie_id, info, language)

        details["similar"] = [
            {
                "id": m["id"],
                "title": m["title"],
                "poster_path": self.get_poster_url(m.get("poster_path", "")),
                "vote_average": m.get("vote_average", 0),
            }
            for m in info.get("similar", {}).get("results", [])[:6]
        ]

        logos = info.get("images", {}).get("logos", [])
        english_logos = [l for l in logos if l.get("iso_639_1") == "en"]
        chosen = english_logos or logos
        if chosen:
            details["logo_path"] = self.get_poster_url(chosen[0].get("file_path", ""), "w500")

        return details

    def get_recommendations(self, content_id: int, content_type: str = "movie") -> Dict[str, Any]:
        data = self._get(f"/{content_type}/{content_id}/recommendations")
        results = []
        for item in data.get("results", [])[:20]:
            if content_type == "movie":
                results.append({
                    "id": item["id"],
                    "title": item["title"],
                    "release_date": item.get("release_date", ""),
                    "poster_path": self.get_poster_url(item.get("poster_path", "")),
                    "overview": item.get("overview", "")[:200],
                    "vote_average": item.get("vote_average", 0),
                })
            else:
                results.append({
                    "id": item["id"],
                    "name": item["name"],
                    "first_air_date": item.get("first_air_date", ""),
                    "poster_path": self.get_poster_url(item.get("poster_path", "")),
                    "overview": item.get("overview", "")[:200],
                    "vote_average": item.get("vote_average", 0),
                })
        return {"results": results, "total_results": data.get("total_results", len(results))}

    def get_watch_providers(self, movie_id: int, country: str = "US") -> Dict[str, Any]:
        try:
            data = self._get(f"/movie/{movie_id}/watch/providers")
        except Exception as e:
            logger.error("Error fetching watch providers: %s", e)
            return {"country": country, "providers": [], "link": ""}

        country_data = data.get("results", {}).get(country, {})
        results: Dict[str, Any] = {"country": country, "link": country_data.get("link", ""), "providers": []}
        seen = set()
        for provider_type in ("flatrate", "rent", "buy", "free"):
            for provider in country_data.get(provider_type, []):
                if provider["provider_id"] in seen:
                    continue
                seen.add(provider["provider_id"])
                results["providers"].append({
                    "provider_id": provider["provider_id"],
                    "provider_name": provider["provider_name"],
                    "logo_path": (
                        f"https://image.tmdb.org/t/p/original{provider['logo_path']}"
                        if provider.get("logo_path") else None
                    ),
                    "display_priority": provider.get("display_priority", 999),
                    "type": provider_type,
                })
        results["providers"].sort(key=lambda p: p["display_priority"])
        return results

    def get_now_playing(self, region: str = "US", page: int = 1) -> Dict[str, Any]:
        data = self._get("/movie/now_playing", region=region, page=page)
        return {
            "results": [
                {
                    "id": m["id"],
                    "title": m["title"],
                    "release_date": m.get("release_date", ""),
                    "poster_path": self.get_poster_url(m.get("poster_path", "")),
                    "backdrop_path": self.get_poster_url(m.get("backdrop_path", ""), "w1280"),
                    "overview": m.get("overview", ""),
                    "vote_average": m.get("vote_average", 0),
                    "popularity": m.get("popularity", 0),
                }
                for m in data.get("results", [])
            ],
            "dates": data.get("dates", {}),
            "total_results": data.get("total_results", 0),
        }

    # -------------------------------------------------------------- people
    def search_person(self, query: str, language: str = "en-US") -> Dict[str, Any]:
        data = self._get("/search/person", query=query, language=language)
        return {
            "results": [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "known_for_department": p.get("known_for_department", ""),
                    "profile_path": self.get_profile_url(p.get("profile_path", "")),
                    "popularity": p.get("popularity", 0),
                    "known_for": [
                        {
                            "id": kf.get("id"),
                            "title": kf.get("title", kf.get("name", "")),
                            "media_type": kf.get("media_type", ""),
                        }
                        for kf in p.get("known_for", [])[:3]
                    ],
                }
                for p in data.get("results", [])[:5]
            ]
        }

    def get_person_details(self, person_id: int, language: str = "en-US") -> Dict[str, Any]:
        info = self._get(f"/person/{person_id}", append_to_response="movie_credits,images", language=language)
        details = {
            "id": info["id"],
            "name": info["name"],
            "biography": info.get("biography", ""),
            "birthday": info.get("birthday", ""),
            "deathday": info.get("deathday", ""),
            "place_of_birth": info.get("place_of_birth", ""),
            "profile_path": self.get_profile_url(info.get("profile_path", "")),
            "known_for_department": info.get("known_for_department", ""),
            "popularity": info.get("popularity", 0),
        }
        credits = info.get("movie_credits", {})
        all_movies = credits.get("cast", []) + credits.get("crew", [])
        seen = set()
        unique = []
        for m in all_movies:
            if m["id"] not in seen:
                seen.add(m["id"])
                unique.append(m)
        details["filmography"] = [
            {
                "id": m["id"],
                "title": m["title"],
                "character": m.get("character", m.get("job", "")),
                "release_date": m.get("release_date", ""),
                "poster_path": self.get_poster_url(m.get("poster_path", "")),
                "vote_average": m.get("vote_average", 0),
            }
            for m in sorted(unique, key=lambda x: x.get("release_date", "") or "0000", reverse=True)
        ]
        details["total_movie_count"] = len(details["filmography"])
        return details

    # -------------------------------------------------------------- trends
    def get_trending(self, media_type: str = "movie", time_window: str = "week", language: str = "en-US") -> Dict[str, Any]:
        data = self._get(f"/trending/{media_type}/{time_window}", language=language)
        return {
            "results": [
                {
                    "id": item["id"],
                    "title": item.get("title", item.get("name", "")),
                    "overview": item.get("overview", ""),
                    "poster_path": self.get_poster_url(item.get("poster_path", "")),
                    "vote_average": item.get("vote_average", 0),
                    "release_date": item.get("release_date", item.get("first_air_date", "")),
                }
                for item in data.get("results", [])[:10]
            ]
        }

    def get_trending_tv(self, time_window: str = "week", language: str = "en-US") -> Dict[str, Any]:
        data = self._get(f"/trending/tv/{time_window}", language=language)
        return {
            "results": [
                {
                    "id": item["id"],
                    "name": item.get("name", ""),
                    "overview": item.get("overview", ""),
                    "poster_path": self.get_poster_url(item.get("poster_path", "")),
                    "vote_average": item.get("vote_average", 0),
                    "first_air_date": item.get("first_air_date", ""),
                }
                for item in data.get("results", [])[:10]
            ]
        }

    def discover_by_genre(self, genre_ids: List[int], page: int = 1, language: str = "en-US") -> Dict[str, Any]:
        data = self._get(
            "/discover/movie",
            with_genres=",".join(map(str, genre_ids)),
            page=page,
            sort_by="popularity.desc",
            language=language,
        )
        return {
            "results": [
                {
                    "id": m["id"],
                    "title": m["title"],
                    "overview": m.get("overview", ""),
                    "poster_path": self.get_poster_url(m.get("poster_path", "")),
                    "vote_average": m.get("vote_average", 0),
                    "release_date": m.get("release_date", ""),
                }
                for m in data.get("results", [])[:10]
            ]
        }

    def get_genres(self) -> Dict[str, Any]:
        data = self._get("/genre/movie/list")
        return {"genres": data.get("genres", [])}

    def discover_movies_advanced(self, filters: Dict[str, Any], page: int = 1,
                                 language: str = "en-US") -> Dict[str, Any]:
        """Discover movies by any combination of year/decade, genre, rating
        and MPAA certification.

        `filters` uses the agent's own key names; this maps them onto TMDB's
        dotted query parameters. Passing them as **kwargs is fine even though
        "primary_release_date.gte" is not an identifier -- CPython forwards
        arbitrary string keys into a **params catch-all.
        """
        params: Dict[str, Any] = {
            "page": page,
            "language": language,
            "sort_by": filters.get("sort_by", "popularity.desc"),
        }
        if "year" in filters:
            params["primary_release_year"] = filters["year"]
        if "year_gte" in filters:
            params["primary_release_date.gte"] = f"{filters['year_gte']}-01-01"
        if "year_lte" in filters:
            params["primary_release_date.lte"] = f"{filters['year_lte']}-12-31"
        if "genre_ids" in filters:
            params["with_genres"] = ",".join(map(str, filters["genre_ids"]))
        if "vote_average_gte" in filters:
            params["vote_average.gte"] = filters["vote_average_gte"]
        if "certification" in filters:
            # TMDB ignores `certification` unless the country is named too.
            params["certification_country"] = "US"
            params["certification"] = filters["certification"]

        data = self._get("/discover/movie", **params)
        return {
            "results": [
                {
                    "id": m["id"],
                    "title": m["title"],
                    "overview": m.get("overview", ""),
                    "poster_path": self.get_poster_url(m.get("poster_path", "")),
                    "vote_average": m.get("vote_average", 0),
                    "release_date": m.get("release_date", ""),
                }
                for m in data.get("results", [])[:10]
            ],
            "total_results": data.get("total_results", 0),
        }

    # ------------------------------------------------------------------ tv
    def search_tv(self, query: str, page: int = 1, language: str = "en-US") -> Dict[str, Any]:
        data = self._get("/search/tv", query=query, page=page, language=language)
        return {
            "results": [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "first_air_date": s.get("first_air_date", ""),
                    "overview": s.get("overview", ""),
                    "poster_path": self.get_poster_url(s.get("poster_path", "")),
                    "vote_average": s.get("vote_average", 0),
                    "popularity": s.get("popularity", 0),
                }
                for s in data.get("results", [])[:10]
            ],
            "total_results": data.get("total_results", 0),
        }

    def get_tv_details(self, tv_id: int, language: str = "en-US") -> Dict[str, Any]:
        info = self._get(
            f"/tv/{tv_id}",
            append_to_response="credits,videos,similar,content_ratings,watch/providers,images",
            language=language,
            include_video_language=self._video_languages(language),
        )
        details = {
            "id": info["id"],
            "name": info["name"],
            "tagline": info.get("tagline", ""),
            "overview": info.get("overview", ""),
            "first_air_date": info.get("first_air_date", ""),
            "last_air_date": info.get("last_air_date", ""),
            "episode_run_time": info.get("episode_run_time", []),
            "genres": [g["name"] for g in info.get("genres", [])],
            "vote_average": info.get("vote_average", 0),
            "vote_count": info.get("vote_count", 0),
            "poster_path": self.get_poster_url(info.get("poster_path", "")),
            "backdrop_path": self.get_poster_url(info.get("backdrop_path", ""), "w1280"),
            "homepage": info.get("homepage", ""),
            "status": info.get("status", ""),
            "type": info.get("type", ""),
            "number_of_episodes": info.get("number_of_episodes", 0),
            "number_of_seasons": info.get("number_of_seasons", 0),
            "networks": [n["name"] for n in info.get("networks", [])],
            "created_by": [c["name"] for c in info.get("created_by", [])],
            "production_companies": [c["name"] for c in info.get("production_companies", [])[:3]],
            "seasons": [],
            "content_rating": "NR",
        }
        for rating in info.get("content_ratings", {}).get("results", []):
            if rating["iso_3166_1"] == "US":
                details["content_rating"] = rating.get("rating", "NR")
                break

        for season in info.get("seasons", []):
            if season.get("season_number", 0) >= 0:
                details["seasons"].append({
                    "id": season["id"],
                    "name": season["name"],
                    "season_number": season["season_number"],
                    "episode_count": season["episode_count"],
                    "air_date": season.get("air_date", ""),
                    "overview": season.get("overview", ""),
                    "poster_path": self.get_poster_url(season.get("poster_path", "")),
                })
        details["seasons"].sort(key=lambda s: s["season_number"])

        credits = info.get("credits", {})
        details["cast"] = [
            {
                "id": p["id"],
                "name": p["name"],
                "character": p.get("character", ""),
                "profile_path": self.get_profile_url(p.get("profile_path", "")),
                "order": p.get("order", 999),
            }
            for p in credits.get("cast", [])[:10]
        ]
        details["crew"] = [
            {
                "id": p["id"],
                "name": p["name"],
                "job": p["job"],
                "department": p["department"],
                "profile_path": self.get_profile_url(p.get("profile_path", "")),
            }
            for p in credits.get("crew", [])
            if p["job"] in ("Executive Producer", "Producer", "Creator")
        ][:5]

        details["videos"] = self._playable_videos("tv", tv_id, info, language)

        details["similar"] = [
            {
                "id": s["id"],
                "name": s["name"],
                "poster_path": self.get_poster_url(s.get("poster_path", "")),
                "vote_average": s.get("vote_average", 0),
            }
            for s in info.get("similar", {}).get("results", [])[:6]
        ]

        logos = info.get("images", {}).get("logos", [])
        english_logos = [l for l in logos if l.get("iso_639_1") == "en"]
        chosen = english_logos or logos
        if chosen:
            details["logo_path"] = self.get_poster_url(chosen[0].get("file_path", ""), "w500")

        return details

    def get_tv_season(self, tv_id: int, season_number: int, language: str = "en-US") -> Dict[str, Any]:
        info = self._get(f"/tv/{tv_id}/season/{season_number}", language=language)
        details = {
            "id": info["id"],
            "name": info["name"],
            "season_number": info["season_number"],
            "air_date": info.get("air_date", ""),
            "overview": info.get("overview", ""),
            "poster_path": self.get_poster_url(info.get("poster_path", "")),
            "episodes": [],
        }
        for ep in info.get("episodes", []):
            details["episodes"].append({
                "id": ep["id"],
                "name": ep["name"],
                "episode_number": ep["episode_number"],
                "air_date": ep.get("air_date", ""),
                "overview": ep.get("overview", ""),
                "runtime": ep.get("runtime", 0),
                "still_path": self.get_poster_url(ep.get("still_path", ""), "w500"),
                "vote_average": ep.get("vote_average", 0),
            })
        return details

    def discover_tv_advanced(self, filters: Dict[str, Any], page: int = 1,
                             language: str = "en-US") -> Dict[str, Any]:
        """TV counterpart to discover_movies_advanced. TMDB names the air-date
        filters differently for TV, and has no certification filter here."""
        params: Dict[str, Any] = {
            "page": page,
            "language": language,
            "sort_by": filters.get("sort_by", "popularity.desc"),
        }
        if "first_air_year" in filters:
            params["first_air_date_year"] = filters["first_air_year"]
        if "air_date_gte" in filters:
            params["air_date.gte"] = filters["air_date_gte"]
        if "air_date_lte" in filters:
            params["air_date.lte"] = filters["air_date_lte"]
        if "genre_ids" in filters:
            params["with_genres"] = ",".join(map(str, filters["genre_ids"]))
        if "vote_average_gte" in filters:
            params["vote_average.gte"] = filters["vote_average_gte"]

        data = self._get("/discover/tv", **params)
        return {
            "results": [
                {
                    "id": s["id"],
                    "name": s["name"],
                    "overview": s.get("overview", ""),
                    "poster_path": self.get_poster_url(s.get("poster_path", "")),
                    "vote_average": s.get("vote_average", 0),
                    "first_air_date": s.get("first_air_date", ""),
                }
                for s in data.get("results", [])[:10]
            ],
            "total_results": data.get("total_results", 0),
        }

    def get_tv_genres(self) -> Dict[str, Any]:
        # Distinct from get_genres(): TMDB keeps separate movie and TV genre
        # lists and the ids do not line up, so resolving a TV genre name
        # against the movie list selects the wrong id.
        data = self._get("/genre/tv/list")
        return {"genres": data.get("genres", [])}

    # --------------------------------------------------------------- multi
    def multi_search(self, query: str, page: int = 1, language: str = "en-US") -> Dict[str, Any]:
        data = self._get("/search/multi", query=query, page=page, language=language)
        results = []
        for item in data.get("results", [])[:15]:
            media_type = item.get("media_type")
            if media_type == "movie":
                results.append({
                    "media_type": "movie",
                    "id": item["id"],
                    "title": item["title"],
                    "release_date": item.get("release_date", ""),
                    "overview": item.get("overview", ""),
                    "poster_path": self.get_poster_url(item.get("poster_path", "")),
                    "vote_average": item.get("vote_average", 0),
                    "popularity": item.get("popularity", 0),
                })
            elif media_type == "tv":
                results.append({
                    "media_type": "tv",
                    "id": item["id"],
                    "name": item["name"],
                    "first_air_date": item.get("first_air_date", ""),
                    "overview": item.get("overview", ""),
                    "poster_path": self.get_poster_url(item.get("poster_path", "")),
                    "vote_average": item.get("vote_average", 0),
                    "popularity": item.get("popularity", 0),
                })
            elif media_type == "person":
                results.append({
                    "media_type": "person",
                    "id": item["id"],
                    "name": item["name"],
                    "known_for_department": item.get("known_for_department", ""),
                    "profile_path": self.get_profile_url(item.get("profile_path", "")),
                    "popularity": item.get("popularity", 0),
                    "known_for": [
                        {
                            "id": kf.get("id"),
                            "title": kf.get("title", kf.get("name", "")),
                            "media_type": kf.get("media_type", ""),
                        }
                        for kf in item.get("known_for", [])[:2]
                    ],
                })
        return {"results": results, "total_results": data.get("total_results", len(results))}
