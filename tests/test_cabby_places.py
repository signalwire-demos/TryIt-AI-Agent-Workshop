"""Cabby geocodes through Places API (New), not the legacy Places API.

Live 2026-08-07: the deployment had GOOGLE_MAPS_API_KEY set and every address
still failed. Cause: the SDK's GoogleMapsClient calls the LEGACY endpoints
(maps.googleapis.com/maps/api/place/...), while the project had "Places API
(New)" enabled. Google treats those as separate products, so the legacy calls
answered REQUEST_DENIED for every lookup.

experiences/cabby/places.py talks to places.googleapis.com instead. Text
Search (New) returns formattedAddress AND location in ONE response, so it also
replaces the legacy two-call autocomplete -> place-details dance.
"""
import logging

import pytest

from experiences.cabby.places import PlacesClient

SEARCH_TEXT_URL = "https://places.googleapis.com/v1/places:searchText"


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.text = str(payload)

    def json(self):
        return self._payload


def _ok(address="1060 W Addison St, Chicago, IL 60613, USA",
        lat=41.9484, lng=-87.6553):
    return _Resp({"places": [{"formattedAddress": address,
                              "location": {"latitude": lat, "longitude": lng},
                              "displayName": {"text": "Home"}}]})


@pytest.fixture
def captured(monkeypatch):
    """Capture the outbound request instead of calling Google."""
    seen = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        seen["url"] = url
        seen["headers"] = headers or {}
        seen["body"] = json or {}
        return seen.get("response") or _ok()

    monkeypatch.setattr("experiences.cabby.places.requests.post", fake_post)
    return seen


def test_it_calls_the_new_places_endpoint_not_the_legacy_one(captured):
    PlacesClient("k").validate_address("1060 West Addison Street")
    assert captured["url"] == SEARCH_TEXT_URL
    assert "maps.googleapis.com" not in captured["url"], (
        "still on the legacy host, which is the exact API that was denied")


def test_the_key_rides_in_the_header_not_the_query_string(captured):
    PlacesClient("secret-key").validate_address("1060 West Addison Street")
    assert captured["headers"].get("X-Goog-Api-Key") == "secret-key"
    assert "secret-key" not in captured["url"], (
        "a key in the URL lands in access logs and proxy history")


def test_a_field_mask_is_sent_because_the_new_api_requires_one(captured):
    PlacesClient("k").validate_address("1060 West Addison Street")
    mask = captured["headers"].get("X-Goog-FieldMask", "")
    assert "places.formattedAddress" in mask and "places.location" in mask, (
        "Text Search (New) returns 400 INVALID_ARGUMENT without a field mask")


def test_one_call_yields_both_address_and_coordinates(captured):
    out = PlacesClient("k").validate_address("1060 West Addison Street")
    assert out == {"address": "1060 W Addison St, Chicago, IL 60613, USA",
                   "lat": 41.9484, "lng": -87.6553}


def test_a_pickup_bias_is_sent_so_short_queries_find_the_nearest_match(captured):
    PlacesClient("k").validate_address("Walmart", bias_lat=41.5, bias_lng=-87.9)
    circle = captured["body"]["locationBias"]["circle"]
    assert circle["center"] == {"latitude": 41.5, "longitude": -87.9}
    assert circle["radius"] > 0
    assert captured["body"].get("rankPreference") == "DISTANCE", (
        "'the nearest Walmart' needs distance ranking, not relevance")


def test_no_bias_means_no_bias_field(captured):
    PlacesClient("k").validate_address("1060 West Addison Street")
    assert "locationBias" not in captured["body"]
    assert "rankPreference" not in captured["body"]


def test_spoken_street_numbers_are_still_normalized(captured):
    """Callers say "ten sixty West Addison". The legacy client did this and
    losing it would regress every voice lookup."""
    PlacesClient("k").validate_address("ten sixty West Addison Street")
    assert "1060" in captured["body"]["textQuery"]


def test_no_results_is_none_not_an_exception(captured, monkeypatch):
    captured["response"] = _Resp({"places": []})
    assert PlacesClient("k").validate_address("asdfqwer zzz") is None


def test_a_refusal_logs_googles_own_words(captured, caplog):
    """The legacy client reduced REQUEST_DENIED to "No autocomplete results
    for: <address>" -- indistinguishable from a genuine miss, which is what
    made this take two live calls to find. Say what Google said."""
    captured["response"] = _Resp(
        {"error": {"code": 403, "status": "PERMISSION_DENIED",
                   "message": "Places API (New) has not been used in project 123 before "
                              "or it is disabled."}},
        status=403)
    with caplog.at_level(logging.WARNING):
        assert PlacesClient("k").validate_address("1060 West Addison Street") is None
    assert "PERMISSION_DENIED" in caplog.text or "403" in caplog.text
    assert "has not been used in project" in caplog.text
    assert "k" != caplog.text.strip()          # the key itself is never logged


def test_no_key_short_circuits_without_a_request(monkeypatch):
    def explode(*a, **k):
        raise AssertionError("must not call Google without a key")
    monkeypatch.setattr("experiences.cabby.places.requests.post", explode)
    assert PlacesClient("").validate_address("anywhere") is None


def test_a_network_failure_degrades_instead_of_raising(monkeypatch, caplog):
    """A live call must never crash over geocoding."""
    import requests as rq

    def boom(*a, **k):
        raise rq.exceptions.Timeout("read timed out")
    monkeypatch.setattr("experiences.cabby.places.requests.post", boom)
    with caplog.at_level(logging.WARNING):
        assert PlacesClient("k").validate_address("1060 West Addison Street") is None
    assert "timed out" in caplog.text.lower()
