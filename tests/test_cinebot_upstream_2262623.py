"""Upstream signalwire-demos/cinebot fixes, ported.

- 2262623: conversation state is per call, not shared by every caller.
- ad5914f / 802629c: the agent is held (with silent hold music) while a
  trailer plays, instead of talking over it every ~15s.
- ad5914f: the Old Hollywood theme (on the shared @signalwire/client SDK)
  and the browser-driven hold refine/release.
"""
import json
import pathlib
import threading

import pytest

from experiences.cinebot import agent as cinebot_mod
from experiences.cinebot.tmdb_client import TMDBClient
from experiences.registry import get

UI = pathlib.Path(__file__).resolve().parent.parent / "web" / "apps" / "cinebot"


def _agent():
    a = get("cinebot")["agent_factory"]()
    a.tmdb = TMDBClient(api_key="k")
    return a


def _call(agent, name, args, call_id):
    return agent.on_function_call(name, args, {"call_id": call_id})


# --- per-call state --------------------------------------------------------

def test_two_callers_do_not_share_browse_state():
    a = _agent()
    tok = cinebot_mod._CURRENT_CALL_ID.set("call-A")
    a.current_movie_id = 1
    a.search_result_mapping = {1: {"id": 1}}
    a.watchlist.append("Dune")
    cinebot_mod._CURRENT_CALL_ID.reset(tok)

    tok = cinebot_mod._CURRENT_CALL_ID.set("call-B")
    assert a.current_movie_id is None
    assert a.search_result_mapping == {}
    assert a.watchlist == []
    cinebot_mod._CURRENT_CALL_ID.reset(tok)

    tok = cinebot_mod._CURRENT_CALL_ID.set("call-A")
    assert a.current_movie_id == 1 and a.watchlist == ["Dune"]
    cinebot_mod._CURRENT_CALL_ID.reset(tok)


def test_on_function_call_binds_the_call_id(monkeypatch):
    a = _agent()
    monkeypatch.setattr(TMDBClient, "get_movie_details",
                        lambda self, mid, language="en-US": {"title": "Colony", "videos": []})
    _call(a, "get_videos", {"content_type": "movie", "content_id": 42}, "call-A")
    # Nothing selected for call-B, so it must be asked to pick something first.
    out = _call(a, "get_videos", {}, "call-B")
    text = out.to_dict()["response"] if hasattr(out, "to_dict") else json.dumps(out)
    assert "select a movie or TV show first" in text
    assert cinebot_mod._CURRENT_CALL_ID.get() is None   # binding released


def test_concurrent_calls_keep_their_own_state():
    a = _agent()
    seen = {}
    barrier = threading.Barrier(2)

    def worker(cid, movie):
        tok = cinebot_mod._CURRENT_CALL_ID.set(cid)
        a.current_movie_id = movie
        barrier.wait()
        seen[cid] = a.current_movie_id
        cinebot_mod._CURRENT_CALL_ID.reset(tok)

    ts = [threading.Thread(target=worker, args=(c, m)) for c, m in (("x", 1), ("y", 2))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert seen == {"x": 1, "y": 2}


# --- trailer hold ----------------------------------------------------------

def _play(monkeypatch, call_id="call-T"):
    a = _agent()
    monkeypatch.setattr(TMDBClient, "get_movie_details",
                        lambda self, mid, language="en-US": {
                            "title": "Colony",
                            "videos": [{"key": "t1", "type": "Trailer", "site": "YouTube"}]})
    return _call(a, "get_videos", {"content_type": "movie", "content_id": 42}, call_id).to_dict()


def test_get_videos_holds_with_the_result_and_says_little(monkeypatch):
    out = _play(monkeypatch)
    assert out["response"] == "Playing it now."
    holds = [act["hold"] for act in out["action"] if "hold" in act]
    assert holds == [cinebot_mod.TRAILER_HOLD_DEFAULT]
    assert isinstance(holds[0], int)          # SWML hold action takes an int
    assert cinebot_mod.trailer_call_known("call-T")
    assert '"call_id": "call-T"' in json.dumps(out["action"])


def test_hold_music_is_silence(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_URL", "https://show.example.com")
    a = get("cinebot")["agent_factory"]()
    a.on_swml_request({"call": {"call_id": "c-1"}}, "/agents/cinebot")
    assert "https://show.example.com/static/apps/cinebot/silence.mp3" in a._render_swml()
    assert (UI / "silence.mp3").stat().st_size > 0


class _FakeCalling:
    def __init__(self):
        self.calls = []

    def ai_hold(self, call_id, **params):
        self.calls.append(("hold", call_id, params))

    def ai_unhold(self, call_id, **params):
        self.calls.append(("unhold", call_id, params))


@pytest.fixture
def fake_rest(client, monkeypatch):
    from types import SimpleNamespace
    from swx import provision
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = "house.signalwire.com", "hp", "ht"
    calling = _FakeCalling()
    used = []

    def fake_client_for(creds):
        used.append(creds)
        return SimpleNamespace(calling=calling)

    monkeypatch.setattr(provision, "client_for", fake_client_for)
    return calling, used


def test_hold_endpoint_rejects_unknown_calls(client, fake_rest):
    calling, _ = fake_rest
    r = client.post("/api/cinebot/trailer/hold", json={"call_id": "never-served", "seconds": 90})
    assert r.status_code == 403
    r = client.post("/api/cinebot/trailer/unhold", json={"call_id": "never-served"})
    assert r.status_code == 403
    assert calling.calls == []


def test_hold_endpoint_sends_timeout_as_string_and_clamps(client, fake_rest, monkeypatch):
    calling, used = fake_rest
    _play(monkeypatch, "call-H")
    r = client.post("/api/cinebot/trailer/hold", json={"call_id": "call-H", "seconds": 99999})
    assert r.status_code == 200 and r.json() == {"held": True, "seconds": cinebot_mod.TRAILER_HOLD_MAX}
    assert calling.calls[-1] == ("hold", "call-H", {"timeout": str(cinebot_mod.TRAILER_HOLD_MAX)})
    assert used[-1]["space"] == "house.signalwire.com"
    r = client.post("/api/cinebot/trailer/unhold", json={"call_id": "call-H"})
    assert r.status_code == 200 and calling.calls[-1] == ("unhold", "call-H", {})


def test_hold_endpoint_bad_body(client, fake_rest):
    r = client.post("/api/cinebot/trailer/hold", content=b"not json",
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 400


# --- UI port ---------------------------------------------------------------

def test_ui_is_len_latest_with_showcase_wiring():
    html = (UI / "index.html").read_text()
    js = (UI / "app.js").read_text()
    # Keeps the SDK + bridge every hosted demo shares (the bridge's async
    # factory wrapper cannot be called with `new`, which upstream rc.3 does).
    assert "cdn.signalwire.com/@signalwire/client" in html
    assert html.index("/apps/_bridge.js") < html.index("@signalwire/client")
    assert "marquee" in html.lower() or "marquee" in (UI / "styles.css").read_text().lower()
    assert 'href="/favicon.png"' not in html
    assert "fetch('/api/token/cinebot')" in js and "/get_token')" not in js
    assert "fetch('/api/cinebot/trailer/hold'" in js
    assert "fetch('/api/cinebot/trailer/unhold'" in js
    assert "fetch('/trailer/" not in js
    assert "autoGainControl: false" in js
    assert "trailerCallId = eventData.data.call_id" in js
