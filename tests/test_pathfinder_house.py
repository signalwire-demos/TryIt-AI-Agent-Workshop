"""Pathfinder runs on the house space when no Space is connected.

Every other demo falls back to the app's house space, and Pathfinder must too
rather than being gated on a connected Space. Its dial is on-net only, so it may use
house creds -- under the per-session quota, with a per-tree IVR handler so
anonymous visitors sharing the house space can't swap each other's trees.
"""
import pytest

HOUSE = {"space": "house.signalwire.com", "project_id": "house-p", "token": "house-t"}


@pytest.fixture
def house(client):
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = HOUSE["space"], HOUSE["project_id"], HOUSE["token"]
    assert s.house_creds == HOUSE
    return s


@pytest.fixture
def fake_run(monkeypatch):
    from routes import pathfinder_api
    from swx import provision

    seen = {"ensure": [], "dial": []}

    def fake_ensure_handler(creds, key, settings, query=None, name_suffix=None):
        seen["ensure"].append({"creds": creds, "key": key, "query": query,
                               "name_suffix": name_suffix})
        suffix = f"-{name_suffix}" if name_suffix else ""
        return {"resource_id": "r", "address_id": "a",
                "address": f"/public/showcase-{key}{suffix}"}

    def fake_dial(creds, navigator_url, target):
        seen["dial"].append({"creds": creds, "target": target})
        return {"id": "call-h"}

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure_handler)
    monkeypatch.setattr(pathfinder_api, "_dial", fake_dial)
    return seen


def test_run_falls_back_to_house_creds(client, house, fake_run):
    r = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r.status_code == 200, r.text
    assert r.json()["space"] == "house"
    assert fake_run["dial"][0]["creds"] == HOUSE          # no internal marker leaks
    assert fake_run["ensure"][0]["creds"] == HOUSE


def test_house_runs_get_a_fixed_per_tree_ivr_handler(client, house, fake_run):
    from experiences.pathfinder.trees import TREES
    keys = list(TREES)[:2]
    for k in keys:
        assert client.post("/api/pathfinder/run", json={"tree": k}).status_code == 200
    got = [(e["query"], e["name_suffix"]) for e in fake_run["ensure"]]
    assert got == [(f"tree={k}", k) for k in keys]
    assert [d["target"] for d in fake_run["dial"]] == [
        f"/public/showcase-pathfinder_ivr-{k}" for k in keys]


def test_connected_space_still_wins_over_house(client, house, fake_run, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "mine.signalwire.com", "project_id": "p-1", "token": "tok-1"})
    r = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r.status_code == 200
    assert r.json()["space"] == "connected"
    assert fake_run["dial"][0]["creds"]["space"] == "mine.signalwire.com"
    assert fake_run["ensure"][0]["name_suffix"] is None


def test_house_runs_hit_the_per_session_quota(client, house, fake_run):
    house.token_rate_limit = 1
    assert client.post("/api/pathfinder/run", json={"tree": "pharmacy"}).status_code == 200
    r = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r.status_code == 429
    assert "Run limit" in r.json()["detail"]


def test_failed_house_run_does_not_burn_session_quota(client, house, fake_run, monkeypatch):
    from routes import pathfinder_api
    house.token_rate_limit = 1
    monkeypatch.setattr(pathfinder_api, "_dial",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert client.post("/api/pathfinder/run", json={"tree": "pharmacy"}).status_code == 502
    monkeypatch.setattr(pathfinder_api, "_dial", lambda *a, **kw: {"id": "ok"})
    assert client.post("/api/pathfinder/run", json={"tree": "pharmacy"}).status_code == 200


def test_ensure_handler_name_suffix_names_its_own_resource(monkeypatch):
    from types import SimpleNamespace
    from swx import provision

    seen = {}

    def fake_with_client(client, name, target_url, prefer_video, allow_repoint=True):
        seen.update(name=name, url=target_url)
        return {}

    monkeypatch.setattr(provision, "client_for", lambda creds: object())
    monkeypatch.setattr(provision, "_ensure_handler_with_client", fake_with_client)
    settings = SimpleNamespace(stable_public_host=True)
    monkeypatch.setattr(provision, "authed_url", lambda s, path: f"https://app{path}")
    provision.ensure_handler(HOUSE, "pathfinder_ivr", settings,
                             query="tree=pharmacy", name_suffix="pharmacy")
    assert seen["name"] == provision.handler_name("pathfinder_ivr") + "-pharmacy"
    assert seen["url"] == "https://app/agents/pathfinder_ivr?tree=pharmacy"
