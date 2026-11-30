"""The side menu opens with a "Learn the SDK" section.

2026-09-25: the Post-Prompt Viewer sat alone under "More demos" at the bottom
of the menu. It now leads the menu with the workshop and the SignalWire
Recipes link-out, which opens signalwire.com's demos page in a new tab.
"""
from experiences.registry import LEARN_GROUP, get, rail_groups

RECIPES_URL = "https://signalwire.com/developers/demos/"


def _groups(client):
    return client.get("/api/nav").json()["groups"]


def test_learn_section_leads_the_menu_with_three_rows(client):
    first = _groups(client)[0]
    assert first["group"] == LEARN_GROUP
    assert [i["key"] for i in first["items"]] == ["workshop", "postpromptviewer", "recipes"]
    titles = [i["title"] for i in first["items"]]
    assert titles == ["SignalWire SDK Workshop", "Post-Prompt Viewer", "SignalWire Recipes"]


def test_rows_link_where_they_should(client):
    rows = {i["key"]: i for i in _groups(client)[0]["items"]}
    assert rows["workshop"]["href"] == "/"
    assert not rows["workshop"].get("external")
    # The viewer keeps its in-shell iframe deep link.
    assert rows["postpromptviewer"]["href"] == "/experiences#/postpromptviewer"
    assert rows["recipes"]["href"] == RECIPES_URL
    assert rows["recipes"]["external"] is True      # nav-drawer.js -> target=_blank


def test_viewer_is_listed_once_and_more_demos_is_gone(client):
    groups = _groups(client)
    keys = [i["key"] for g in groups for i in g["items"]]
    assert keys.count("postpromptviewer") == 1
    assert "More demos" not in [g["group"] for g in groups]


def test_overview_order_is_unchanged():
    # The gallery overview still opens on the demos; the learn group trails.
    names = [g["group"] for g in rail_groups()]
    assert names[0] == "AI agents at work"
    assert names[-1] == LEARN_GROUP
    assert get("postpromptviewer")["group"] == LEARN_GROUP


def test_drawer_fallback_keeps_workshop_and_recipes(client):
    js = client.get("/static/nav-drawer.js").text
    assert "Learn the SDK" in js
    assert RECIPES_URL in js
    assert "external: true" in js
    assert "(item.external ? ' target=\"_blank\" rel=\"noopener\"'" in js
