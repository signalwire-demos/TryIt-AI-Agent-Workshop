def test_registry_has_concierge(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/r.db")
    import db as dbmod
    dbmod.init_db(f"sqlite:///{tmp_path}/r.db")
    from experiences.registry import EXPERIENCES, get
    keys = [e["key"] for e in EXPERIENCES]
    assert "concierge" in keys
    entry = get("concierge")
    assert entry["route"] == "/agents/concierge"
    assert entry["loc"] > 50 and entry["tool_count"] == 4
    agent = entry["agent_factory"]()
    assert agent.get_name() == "concierge"
    assert get("nope") is None


def test_registry_source_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/r2.db")
    import db as dbmod
    dbmod.init_db(f"sqlite:///{tmp_path}/r2.db")
    from experiences.registry import EXPERIENCES
    # Penny is the SDK's own full-guardrails tutorial, so it is the one port
    # that lives in signalwire/signalwire-python rather than signalwire-demos.
    sdk_tutorial = "https://github.com/signalwire/signalwire-python/tree/"
    for entry in EXPERIENCES:
        assert (entry["source_repo"].startswith("https://github.com/signalwire-demos/")
                or entry["source_repo"].startswith(sdk_tutorial)), entry["key"]


def test_workshop_entry_hidden(tmp_path, monkeypatch):
    # M13: the workshop is the site landing page now ("/"), so its old
    # gallery spotlight entry is hidden -- kept only so deep links to
    # /experiences/workshop 404 gracefully instead of vanishing outright.
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/r3.db")
    import db as dbmod
    dbmod.init_db(f"sqlite:///{tmp_path}/r3.db")
    from experiences.registry import get, rail_groups
    entry = get("workshop")
    assert entry is not None
    assert entry.get("hidden") is True
    for group in rail_groups():
        assert all(e["key"] != "workshop" for e in group["items"])


def test_all_registered_agents_reachable(client):
    # Every registry route must be a registered SWML endpoint (auth-walled 401,
    # not 404) on the shared server.
    from experiences.registry import EXPERIENCES
    for entry in EXPERIENCES:
        if not entry["live"]:
            continue
        r = client.post(entry["route"])
        assert r.status_code in (401, 403), (entry["key"], r.status_code)
