#!/usr/bin/env python3
"""Check that Cinebot would play a trailer for real tricky titles.

    TMDB_API_KEY=... python scripts/tmdb_live_check.py

WHY this exists: a title like "Colony" can have no playable trailer even
though the code is correct. The unit tests and tests/fixtures/tmdb/ pin the
shapes we know about, but TMDB is unreachable from CI and its data drifts: a title
gains clips, loses its English trailer, gets re-tagged. This asks the real API,
through the same TMDBClient the agent uses, whether get_videos would pick a
playable YouTube video for each title below, and prints a table.

Exits 1 if any title has nothing playable (or a lookup fails). Without
TMDB_API_KEY it prints why and exits 0, so it is safe in any pipeline.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from experiences.cinebot.tmdb_client import TMDBClient  # noqa: E402

# (kind, search query, release/first-air year or None for "any same-titled
# result", why it's tricky). A None year passes when ANY result with exactly
# this title plays -- "Colony" names several films, and the check fails only
# if none of them does.
TITLES = [
    ("movie", "Colony", None, "the incident; several films share the title"),
    ("tv", "Colony", 2016, "TV series sharing the title"),
    ("movie", "Amélie", 2001, "unicode title, French original"),
    ("movie", "WALL·E", 2008, "punctuation in the title"),
    ("movie", "Parasite", 2019, "Korean original, many clips"),
    ("movie", "Drishyam", 2013, "Malayalam original"),
    ("movie", "Crouching Tiger, Hidden Dragon", 2000, "Mandarin original, comma"),
]


def _year(item, kind):
    return (item.get("release_date" if kind == "movie" else "first_air_date") or "")[:4]


def _title(item, kind):
    return item.get("title" if kind == "movie" else "name", "")


def check(client, kind, query, year):
    """Rows of (title, year, id, pick-or-reason, ok) for the matching results."""
    search = client.search_movie if kind == "movie" else client.search_tv
    details = client.get_movie_details if kind == "movie" else client.get_tv_details
    hits = [h for h in search(query)["results"]
            if _title(h, kind).casefold() == query.casefold()
            and (year is None or _year(h, kind) == str(year))]
    if not hits:
        return [(query, year or "-", "-", "not found on TMDB", False)]
    rows = []
    for h in hits[:5]:
        videos = details(h["id"])["videos"]
        # Exactly what get_videos plays: the first ranked video.
        pick = videos[0] if videos else None
        ok = bool(pick and pick["site"] == "YouTube" and pick["key"])
        desc = (f"{pick['type']} [{pick.get('language') or '-'}] "
                f"youtu.be/{pick['key']}" if ok else "nothing playable")
        rows.append((_title(h, kind), _year(h, kind) or "-", h["id"], desc, ok))
    return rows


def main() -> int:
    key = os.getenv("TMDB_API_KEY")
    if not key:
        print("TMDB_API_KEY is not set; skipping the live TMDB trailer check.")
        return 0
    client = TMDBClient(api_key=key)
    failures = 0
    print(f"{'kind':<6} {'title':<34} {'year':<5} {'tmdb id':<9} {'result':<8} pick")
    for kind, query, year, why in TITLES:
        try:
            rows = check(client, kind, query, year)
        except Exception as e:  # TMDBRequestError is already key-scrubbed
            rows = [(query, year or "-", "-", f"lookup failed: {e}", False)]
        # A None year needs one playable same-titled result; a pinned year
        # needs that exact title to play.
        passed = any(r[4] for r in rows)
        failures += not passed
        for title, yr, tid, desc, ok in rows:
            mark = "PASS" if ok else ("fail" if not passed else "-")
            print(f"{kind:<6} {title[:34]:<34} {yr:<5} {str(tid):<9} {mark:<8} {desc}")
        print(f"{'':<6} ({why})")
    print()
    if failures:
        print(f"{failures} of {len(TITLES)} titles would not play a trailer.")
        return 1
    print(f"All {len(TITLES)} titles would play a trailer.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
