"""Blackjack's dealer loops track signalwire-demos/blackjack.

Upstream moved Sigmond's casino loops to 1920x1080 (ee682dc) and re-boxed the
frame to 16:9 with a click-to-play still (c688ac6). The port kept the old
1620x1080 pair and the 3:2 frame, so tryit.signalwire.com showed stale clips.
"""
import pathlib
import struct

import pytest

APP_DIR = (pathlib.Path(__file__).resolve().parent.parent
           / "web" / "apps" / "blackjack")


def _video_size(path: pathlib.Path) -> tuple[int, int]:
    """Largest track width/height from the mp4's tkhd boxes (16.16 fixed)."""
    data = path.read_bytes()
    best = (0, 0)
    i = data.find(b"tkhd")
    while i != -1:
        version = data[i + 4]
        off = i + 4 + (88 if version == 1 else 76)
        w, h = struct.unpack(">II", data[off:off + 8])
        best = max(best, (w >> 16, h >> 16))
        i = data.find(b"tkhd", i + 4)
    return best


@pytest.mark.parametrize("name", ["sigmond_bj_idle.mp4", "sigmond_bj_talking.mp4"])
def test_dealer_loops_are_1080p(name):
    assert _video_size(APP_DIR / name) == (1920, 1080)


def test_frame_is_16_by_9_to_match_the_loops():
    html = (APP_DIR / "index.html").read_text()
    assert "padding-top: 56.25%" in html
    assert "padding-top: 66.67%" not in html


def test_placeholder_ships_and_survives_teardown():
    assert (APP_DIR / "placeholder.png").stat().st_size > 0
    html = (APP_DIR / "index.html").read_text()
    assert 'id="video-placeholder"' in html
    js = (APP_DIR / "app.js").read_text()
    # handleDisconnect must not wipe the placeholder along with the SDK video.
    assert "while (videoContainer.firstChild)" not in js
    assert "child.id !== 'video-placeholder'" in js
    assert "closest('#video-placeholder')" in js
