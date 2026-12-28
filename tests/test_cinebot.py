"""Cinebot port: registry contract, hosted UI, token minting, TMDB-unset
degradation."""
import logging
from pathlib import Path

from experiences.registry import get


def test_registry_entry():
    e = get("cinebot")
    assert e["route"] == "/agents/cinebot"
    assert e["group"] == "Video avatars"
    assert e["channel"] == "video" and e["live"] is True
    assert e["hosted_ui"] is True
    assert e["agent_factory"] is not None
    assert e["external_url"] is None


def test_agent_tools_present():
    agent = get("cinebot")["agent_factory"]()
    fns = agent._tool_registry.get_all_functions()
    assert {
        "search_movie", "get_movie_details", "search_tv", "get_tv_details",
        "search_person", "get_trending", "get_now_playing",
        "get_movies_by_genre", "get_cast_crew", "get_similar_content",
        "clear_display",
    } <= set(fns.keys())


def test_apps_static_mount_serves_cinebot_ui(client):
    r = client.get("/apps/cinebot/")
    assert r.status_code == 200
    assert "CineBot" in r.text


def test_appjs_wired_to_token_endpoint():
    js = (Path(__file__).resolve().parent.parent
          / "web" / "apps" / "cinebot" / "app.js").read_text()
    assert "/api/token/cinebot" in js
    assert "/get_token" not in js


def test_bridge_and_sdk_script_included():
    html = (Path(__file__).resolve().parent.parent
            / "web" / "apps" / "cinebot" / "index.html").read_text()
    assert "/apps/_bridge.js" in html
    assert "cdn.signalwire.com/@signalwire/client" not in html
    sdk = ('<script src="https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js" '
           'integrity="sha384-R8RdFKLlJyUIOdefTJ/T6O7+QgBKhRkvB6bHJeYyBl64BZH4IyLkiezGj1Qf2GBz" '
           'crossorigin="anonymous"></script>')
    bridge = '<script src="/apps/_bridge.js"></script>'
    assert html.count("cdn.signalwire.com/@signalwire/") == 1
    # SDK first, then the bridge that subclasses it.
    assert sdk in html and html.index(sdk) < html.index(bridge)


def test_appjs_uses_rc_client_api():
    js = (Path(__file__).resolve().parent.parent
          / "web" / "apps" / "cinebot" / "app.js").read_text()
    assert "new SW.SignalWire(new SW.StaticCredentialProvider({ token: currentToken }))" in js
    assert "const SW = window.SignalWire;" in js
    assert "client.isConnected$" in js
    assert "client.dial(currentDestination, {" in js           # address first
    assert "receiveVideo: true" in js and "remoteStream$" in js
    assert "call.subscribe('user_event')" in js and "call.status$" in js
    for old in ("SignalWire.SignalWire({", "rootElement:", "roomSession", ".start()",
                "room.left", "room.joined", "setInputVolume", "sessionStorage"):
        assert old not in js, old


def _connect(client, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})


def test_token_mints_for_cinebot(client, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    monkeypatch.setattr(provision, "ensure_handler",
                         lambda creds, key, settings: {
                             "resource_id": "h", "address_id": "a-1", "address": "/cinebot"})
    monkeypatch.setattr(provision, "mint_guest_token", lambda creds, addr_id: "tok")
    r = client.get("/api/token/cinebot")
    assert r.status_code == 200
    data = r.json()
    assert data["token"] == "tok" and data["address"] == "/cinebot"


def test_tmdb_unset_degrades_without_exception(monkeypatch):
    """No TMDB_API_KEY -> self.tmdb is None -> every lookup tool returns a
    friendly SwaigFunctionResult instead of raising."""
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    agent = get("cinebot")["agent_factory"]()
    assert agent.tmdb is None

    fns = agent._tool_registry.get_all_functions()
    search_movie = fns["search_movie"].handler
    result = search_movie({"query": "Blade Runner"}, {})
    assert "unavailable" in result.response.lower() or "database" in result.response.lower()

    get_trending = fns["get_trending"].handler
    result2 = get_trending({}, {})
    assert "unavailable" in result2.response.lower() or "database" in result2.response.lower()


def test_tmdb_unset_warns_at_boot(monkeypatch, caplog):
    """A missing key is silent until a visitor calls, and then it looks like a
    broken agent rather than a missing secret. tryit.signalwire.com ran this
    way (2026-08-06): get_trending and get_movies_by_genre both answered "the
    movie database isn't available right now" and nothing anywhere said the
    deploy had no TMDB_API_KEY. The boot log is where an operator can see it.
    """
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    with caplog.at_level(logging.WARNING, logger="experiences.cinebot.agent"):
        agent = get("cinebot")["agent_factory"]()
    assert agent.tmdb is None
    warning = " ".join(r.getMessage() for r in caplog.records)
    assert "TMDB_API_KEY" in warning, caplog.text


def test_tmdb_set_does_not_warn(monkeypatch, caplog):
    monkeypatch.setenv("TMDB_API_KEY", "k-for-test")
    with caplog.at_level(logging.WARNING, logger="experiences.cinebot.agent"):
        agent = get("cinebot")["agent_factory"]()
    assert agent.tmdb is not None
    assert "TMDB_API_KEY" not in caplog.text


def test_the_boot_warning_never_leaks_the_key(monkeypatch, caplog):
    """Same rule the request path already follows (see the API-key test
    below): the key never reaches a log line."""
    monkeypatch.setenv("TMDB_API_KEY", "super-secret-value")
    with caplog.at_level(logging.DEBUG):
        get("cinebot")["agent_factory"]()
    assert "super-secret-value" not in caplog.text


def test_tmdb_unset_results_do_not_share_state(monkeypatch):
    """Each degraded-guard return must be its own SwaigFunctionResult
    instance. ShowcaseAgentMixin._wrap_tool appends a tool_activity
    user_event action onto whatever object a tool returns; a single shared
    instance across guards would accumulate actions across every degraded
    call in the agent's lifetime instead of carrying just its own."""
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    agent = get("cinebot")["agent_factory"]()
    fns = agent._tool_registry.get_all_functions()

    result1 = fns["search_movie"].handler({"query": "Dune"}, {})
    result2 = fns["get_trending"].handler({}, {})
    result3 = fns["search_tv"].handler({"query": "The Wire"}, {})

    assert result1 is not result2 is not result3
    assert result1 is not result3

    # Each result's action list holds exactly the one tool_activity event
    # the wrapper appended for *that* call -- never a growing pile from
    # earlier degraded calls sharing the same underlying object.
    for result in (result1, result2, result3):
        actions = result.to_dict().get("action", [])
        assert len(actions) == 1


def test_tmdb_error_never_logs_api_key(monkeypatch, caplog):
    """A simulated TMDB failure must never let the API key reach a log
    line -- not via the HTTPError's ?api_key=... URL, not via chained
    exception context, not via any handler's logger.exception call."""
    import logging
    import requests
    from experiences.cinebot.tmdb_client import TMDBClient

    secret_key = "sw-super-secret-tmdb-key-should-never-leak"

    def fake_get(url, params=None, headers=None, timeout=None):
        # Reproduce what a real 401 from TMDB looks like: requests builds
        # the PreparedRequest URL (with ?api_key=... in it) and embeds that
        # URL verbatim in HTTPError's message.
        full_url = f"{url}?api_key={secret_key}" if params and "api_key" in params else url
        resp = requests.Response()
        resp.status_code = 401
        resp.url = full_url
        resp._content = b'{"status_message": "Invalid API key"}'
        return resp

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setenv("TMDB_API_KEY", secret_key)
    agent = get("cinebot")["agent_factory"]()
    assert agent.tmdb is not None

    fns = agent._tool_registry.get_all_functions()
    with caplog.at_level(logging.ERROR):
        result = fns["search_movie"].handler({"query": "anything"}, {})

    assert secret_key not in caplog.text
    # The tool must still degrade to a spoken response, not raise.
    assert isinstance(result.response, str) and result.response

    # Direct client-level check too: the raised exception's own message
    # (what a bare `logger.exception`/`str(e)` anywhere would capture)
    # must be scrubbed of the key.
    try:
        TMDBClient(api_key=secret_key).search_movie("anything")
    except Exception as e:
        assert secret_key not in str(e)
    else:
        raise AssertionError("expected the faked TMDB response to raise")


def test_discover_content_tool_registered():
    """The 17th tool. Upstream cinebot has discover_content; the showcase
    port had 16 of 17, so filtered browsing ("an R-rated horror movie from
    the 80s rated 7+") had no handler to route to."""
    agent = get("cinebot")["agent_factory"]()
    fns = agent._tool_registry.get_all_functions()
    assert "discover_content" in fns


def test_discover_content_degrades_without_tmdb(monkeypatch):
    monkeypatch.delenv("TMDB_API_KEY", raising=False)
    agent = get("cinebot")["agent_factory"]()
    fns = agent._tool_registry.get_all_functions()
    result = fns["discover_content"].handler({"content_type": "movie"}, {})
    assert "unavailable" in result.response.lower() or "database" in result.response.lower()


def test_discover_movies_advanced_builds_tmdb_params(monkeypatch):
    """Decade, genre, rating and certification must reach TMDB as its own
    dotted query-parameter names, not as the internal filter keys."""
    from experiences.cinebot.tmdb_client import TMDBClient

    seen = {}

    def fake_get(self, path, **params):
        seen["path"] = path
        seen["params"] = params
        return {"results": [], "total_results": 0}

    monkeypatch.setattr(TMDBClient, "_get", fake_get)
    TMDBClient(api_key="k").discover_movies_advanced({
        "year_gte": 1980, "year_lte": 1989,
        "genre_ids": [27], "vote_average_gte": 7.0,
        "certification": "R", "sort_by": "vote_average.desc",
    })

    assert seen["path"] == "/discover/movie"
    p = seen["params"]
    assert p["primary_release_date.gte"] == "1980-01-01"
    assert p["primary_release_date.lte"] == "1989-12-31"
    assert p["with_genres"] == "27"
    assert p["vote_average.gte"] == 7.0
    assert p["certification"] == "R" and p["certification_country"] == "US"
    assert p["sort_by"] == "vote_average.desc"


def test_discover_tv_advanced_builds_tmdb_params(monkeypatch):
    from experiences.cinebot.tmdb_client import TMDBClient

    seen = {}

    def fake_get(self, path, **params):
        seen["path"] = path
        seen["params"] = params
        return {"results": [], "total_results": 0}

    monkeypatch.setattr(TMDBClient, "_get", fake_get)
    TMDBClient(api_key="k").discover_tv_advanced({
        "first_air_year": 2019, "genre_ids": [18, 80], "vote_average_gte": 8.0,
    })

    assert seen["path"] == "/discover/tv"
    p = seen["params"]
    assert p["first_air_date_year"] == 2019
    assert p["with_genres"] == "18,80"
    assert p["vote_average.gte"] == 8.0
    # Movie-only filters must not leak into the TV endpoint.
    assert "certification" not in p


def test_get_tv_genres_uses_tv_endpoint(monkeypatch):
    """Separate from get_genres(): TMDB's movie and TV genre IDs differ, so
    resolving a TV genre against the movie list picks the wrong id."""
    from experiences.cinebot.tmdb_client import TMDBClient

    seen = {}

    def fake_get(self, path, **params):
        seen["path"] = path
        return {"genres": [{"id": 18, "name": "Drama"}]}

    monkeypatch.setattr(TMDBClient, "_get", fake_get)
    out = TMDBClient(api_key="k").get_tv_genres()
    assert seen["path"] == "/genre/tv/list"
    assert out["genres"][0]["name"] == "Drama"


def test_discover_content_reachable_from_steps():
    """Registering the tool is not enough: a step's set_functions list gates
    what the model may call, so a tool absent from every list is dead code."""
    agent = get("cinebot")["agent_factory"]()
    swml = agent._render_swml()
    assert "discover_content" in swml
