"""Process-wide hourly budgets on the paid APIs (api_budget.py)."""
import pytest

import api_budget


def test_allows_up_to_the_cap_then_refuses(monkeypatch):
    monkeypatch.setenv("API_BUDGET_RAPIDAPI_PER_HOUR", "3")
    assert [api_budget.allow("rapidapi", now=0.0) for _ in range(4)] == [True, True, True, False]


def test_budget_rolls_over_after_an_hour(monkeypatch):
    monkeypatch.setenv("API_BUDGET_TRESTLE_PER_HOUR", "1")
    assert api_budget.allow("trestle", now=0.0) is True
    assert api_budget.allow("trestle", now=3599.0) is False
    assert api_budget.allow("trestle", now=3600.0) is True


def test_providers_are_counted_separately(monkeypatch):
    monkeypatch.setenv("API_BUDGET_GOOGLE_MAPS_PER_HOUR", "1")
    assert api_budget.allow("google_maps", now=0.0) is True
    assert api_budget.allow("google_maps", now=1.0) is False
    assert api_budget.allow("tmdb", now=1.0) is True


@pytest.mark.parametrize("raw,expected", [("0", 0), ("-5", 0), ("junk", 300), ("", 300)])
def test_env_override_parsing(monkeypatch, raw, expected):
    monkeypatch.setenv("API_BUDGET_GOOGLE_MAPS_PER_HOUR", raw)
    assert api_budget.limit("google_maps") == expected


def test_spent_tmdb_budget_raises_the_clients_own_error(monkeypatch):
    """Cinebot already turns TMDBRequestError into "the movie database isn't
    available right now", so a spent budget takes that path, with no request."""
    from experiences.cinebot import tmdb_client

    monkeypatch.setenv("API_BUDGET_TMDB_PER_HOUR", "0")
    calls = []
    monkeypatch.setattr(tmdb_client.requests, "get", lambda *a, **k: calls.append(a))
    client = tmdb_client.TMDBClient("k")
    with pytest.raises(tmdb_client.TMDBRequestError, match="budget"):
        client._get("/search/movie", query="x")
    assert calls == []


def test_spent_rapidapi_budget_serves_the_built_in_catalog(monkeypatch):
    from experiences.santa import agent as santa

    monkeypatch.setenv("API_BUDGET_RAPIDAPI_PER_HOUR", "0")
    monkeypatch.setattr(santa.requests, "get",
                        lambda *a, **k: pytest.fail("RapidAPI must not be called"))
    obj = santa.SantaAgent.__new__(santa.SantaAgent)
    obj.rapidapi_key, obj.rapidapi_host = "k", "h"
    sentinel = [{"title": "mock"}]
    monkeypatch.setattr(obj, "_get_mock_products", lambda q: sentinel, raising=False)
    assert obj._search_amazon_products("teddy bear") is sentinel
