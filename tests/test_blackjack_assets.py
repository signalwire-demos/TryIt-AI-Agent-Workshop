"""Blackjack's card art must resolve from wherever the app is mounted.

The app is served from two prefixes (/apps/blackjack/ and /static/blackjack/)
and its images live in its own card_images/ subdirectory. A root-absolute
BASE_URL ('/card_images') resolves to the site root under both, which 404s
every card and the card back -- the table renders with broken images while the
game logic works fine.
"""
import pathlib
import re

_APP_JS = (pathlib.Path(__file__).resolve().parent.parent
           / "web" / "apps" / "blackjack" / "app.js").read_text()
_CARD_DIR = (pathlib.Path(__file__).resolve().parent.parent
             / "web" / "apps" / "blackjack" / "card_images")


def _base_url() -> str:
    m = re.search(r"""const\s+BASE_URL\s*=\s*['"]([^'"]*)['"]""", _APP_JS)
    assert m, "BASE_URL not found in blackjack app.js"
    return m.group(1)


def test_base_url_is_not_root_absolute():
    """A leading slash points at the site root, not at the app's own folder."""
    base = _base_url()
    assert not base.startswith("/"), (
        f"BASE_URL={base!r} resolves from the site root, so every card 404s. "
        "Use a path relative to the app document instead.")


def test_base_url_points_at_the_card_images_dir():
    assert _base_url().rstrip("/").endswith("card_images")


def test_card_back_exists_where_base_url_points():
    """app.js falls back to card_back.png for face-down cards and for any image
    that fails to load, so a missing back turns one broken card into all of
    them."""
    assert (_CARD_DIR / "card_back.png").is_file()


def test_every_rank_suit_name_app_js_builds_exists():
    """app.js builds `${rank}_of_${suit}.png`; a naming drift between that and
    the shipped files is invisible until a specific card is dealt."""
    ranks = ["2", "3", "4", "5", "6", "7", "8", "9", "10",
             "jack", "queen", "king", "ace"]
    suits = ["hearts", "diamonds", "clubs", "spades"]
    missing = [f"{r}_of_{s}.png" for r in ranks for s in suits
               if not (_CARD_DIR / f"{r}_of_{s}.png").is_file()]
    assert not missing, f"card art missing for: {missing}"
