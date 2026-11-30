"""Pure external link-outs (live=False, no spotlight, not hidden, not
external_frame -> rendered as an external rail/nav anchor pointing at a LIVE
hosted demo, never a bare GitHub repo).

cabby and cinebot are in-shell hosted apps (live + hosted_ui), and
`workshop` is `hidden` because it serves as the site landing page, so it is
not reachable through the rail/nav either. Net effect: NO entry in the
registry plays the pure-link-out role that reaches an end user. These tests
assert that fact directly, and pin down cabby/cinebot's hosted behavior and
workshop's hidden 404, so a
future regression (e.g. someone accidentally un-hiding workshop, or a new
demo landing in this state) is caught."""
from experiences.registry import EXPERIENCES, get


def test_no_reachable_pure_linkout_entries_remain():
    for e in EXPERIENCES:
        if e.get("hidden"):
            continue
        is_pure_linkout = (
            e["live"] is False
            and not e.get("spotlight")
            and not e.get("external_frame")
        )
        assert not is_pure_linkout, (
            f"{e['key']} is a reachable pure link-out; if this is intentional, "
            "give it real link-out test coverage instead of this guard"
        )


def test_cabby_and_cinebot_are_hosted_in_shell_apps():
    """These are in-shell hosted apps (live SWAIG agent + hosted_ui), so
    they must NOT redirect externally like a link-out."""
    for key in ("cabby", "cinebot"):
        e = get(key)
        assert e is not None, key
        assert e["live"] is True, key
        assert e.get("hosted_ui") is True, key
        assert e["agent_factory"] is not None, key
        assert e["external_url"] is None, key


def test_workshop_is_hidden_and_404s_on_its_stale_route(client):
    # M13: workshop became the site landing page ("/"); its old gallery
    # entry is kept only so a stale deep link to /experiences/workshop 404s
    # gracefully instead of vanishing or crashing.
    e = get("workshop")
    assert e is not None
    assert e.get("hidden") is True
    assert client.get("/experiences/workshop").status_code == 404


def test_linkout_env_override():
    # _ext() itself is still a general per-key override mechanism, exercised
    # here independent of whether any registry entry currently uses it as a
    # pure link-out.
    from experiences.registry import _ext
    import os
    os.environ["SHOWCASE_LINKOUT_WORKSHOP"] = "https://workshop.example.com"
    try:
        assert _ext("workshop", "https://fallback") == "https://workshop.example.com"
    finally:
        del os.environ["SHOWCASE_LINKOUT_WORKSHOP"]


def test_no_nav_items_marked_external(client):
    # rail_groups() (and therefore /api/nav) excludes hidden entries, and no
    # remaining non-hidden entry is a pure link-out, so nothing should carry
    # the nav's external=True marker -- except the "Learn the SDK" section's
    # SignalWire Recipes row, a menu link rather than a registry demo.
    items = [i for g in client.get("/api/nav").json()["groups"] for i in g["items"]]
    assert [i["key"] for i in items if i.get("external")] == ["recipes"], items
