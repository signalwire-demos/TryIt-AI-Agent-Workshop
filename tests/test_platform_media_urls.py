"""Every media URL the SignalWire platform fetches must resolve, always.

These are not browser assets. Agents hand these URLs to the platform inside
SWML -- `wait_file` on SWAIG functions, and `video_idle_file` /
`video_talking_file` / `background_file` params built by
ShowcaseAgentMixin.media_url(). The AI kernel fetches them DURING a live call,
so a 404 here is silent on our side and audible on the customer's: no hold
audio, or a video avatar that never appears.

That makes the legacy `web/<demo>/` trees production dependencies, not dead
weight -- which is easy to miss, because the same files also exist under
`web/apps/<demo>/` for the hosted UI. This suite is the guard that lets those
duplicates be removed safely: it pins the URL surface, so any dedupe that
breaks a platform fetch fails here rather than on a call.

Extracted from the agents by grep, then asserted against the real app.
"""
import pytest

# Literal `/static/...` strings emitted as SWAIG wait_file values.
WAIT_FILES = [
    "/static/blackjack/bet.mp3",
    "/static/blackjack/deal.mp3",
    "/static/blackjack/hit.mp3",
    "/static/blackjack/shuffling.mp3",
    "/static/cabby/typing.mp3",
    "/static/ginos/keyspressing.mp3",
    "/static/guacamole/keyspressing.mp3",
    "/static/housecall/typing.mp3",
]

# Arguments to media_url(), which renders `{app_url}/static/{filename}`.
MEDIA_URL_PATHS = [
    "afterhours/sigmond_pc_idle.mp4",
    "afterhours/sigmond_pc_talking.mp4",
    "apps/cinebot/background.png",
    "apps/cinebot/cinebot_idle.mp4",
    "apps/cinebot/cinebot_talking.mp4",
    "apps/cinebot/silence.mp3",
    "blackjack/casino.mp3",
    "blackjack/sigmond_bj_idle.mp4",
    "blackjack/sigmond_bj_talking.mp4",
    "guacamole/sigmond_cc_idle.mp4",
    "guacamole/sigmond_cc_talking.mp4",
    "santa/background.mp3",
    "santa/santa_idle.mp4",
    "santa/santa_talking.mp4",
]


@pytest.mark.parametrize("url", WAIT_FILES)
def test_swaig_wait_file_resolves(client, url):
    r = client.get(url)
    assert r.status_code == 200, (
        f"{url} is a SWAIG wait_file; a 404 means silence on a live call")


@pytest.mark.parametrize("path", MEDIA_URL_PATHS)
def test_media_url_asset_resolves(client, path):
    r = client.get(f"/static/{path}")
    assert r.status_code == 200, (
        f"/static/{path} is built by media_url() and fetched by the AI kernel "
        "mid-call; a 404 means a missing video avatar or background audio")


def test_the_url_lists_here_still_match_the_agents():
    """If an agent adds or renames a media URL, this suite must learn about it
    -- otherwise it silently stops guarding the new one."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    src = "".join(p.read_text() for p in (root / "experiences").rglob("*.py"))

    found_wait = set(re.findall(r'"(/static/[^"]+)"', src))
    assert found_wait == set(WAIT_FILES), (
        "literal /static/ URLs in experiences/ drifted from WAIT_FILES: "
        f"only in code={found_wait - set(WAIT_FILES)}, "
        f"only in test={set(WAIT_FILES) - found_wait}")

    found_media = set(re.findall(r'media_url\("([^"]+)"\)', src))
    assert found_media == set(MEDIA_URL_PATHS), (
        "media_url() paths drifted from MEDIA_URL_PATHS: "
        f"only in code={found_media - set(MEDIA_URL_PATHS)}, "
        f"only in test={set(MEDIA_URL_PATHS) - found_media}")
