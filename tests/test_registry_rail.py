from experiences.registry import EXPERIENCES, rail_groups


def test_every_entry_has_rail_fields():
    for e in EXPERIENCES:
        assert e["channel"] in ("video", "voice", "voice+chat")
        assert isinstance(e["group"], str) and e["group"]
        assert isinstance(e["live"], bool)
        assert e["thumb"]


def test_rail_groups_order_and_membership():
    groups = rail_groups()
    names = [g["group"] for g in groups]
    # AI agents at work leads; every non-hidden experience appears exactly once
    assert names[0] == "AI agents at work"
    flat = [e["key"] for g in groups for e in g["items"]]
    assert sorted(flat) == sorted(e["key"] for e in EXPERIENCES if not e.get("hidden"))
    # rail_groups() pins the concierge first in its group, but it is hidden
    # now, so the sidecar leads instead. The pin is a no-op, not gone: un-hide
    # the concierge and it returns to the front of this group.
    assert groups[0]["items"][0]["key"] == "sidecar"


def test_rail_groups_excludes_hidden():
    # sidecar_customer is a real live agent (fabric handler + SWML route) but
    # never a browsable rail entry -- it exists only for the sidecar demo to
    # connect to.
    flat = [e["key"] for g in rail_groups() for e in g["items"]]
    assert "sidecar_customer" not in flat
