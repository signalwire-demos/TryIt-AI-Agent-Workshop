"""Geocoding for Cabby against Places API (New).

WHY THIS EXISTS. The SDK's GoogleMapsClient
(signalwire.skills.google_maps.skill) calls the LEGACY Places endpoints at
maps.googleapis.com/maps/api/place/... Google ships "Places API" and "Places
API (New)" as separate products with separate enablement, so a project that
has only the new one enabled answers REQUEST_DENIED to every legacy call.

Live 2026-08-07 on tryit.signalwire.com: GOOGLE_MAPS_API_KEY was set and every
address still failed, across two calls, because of exactly that split. The SDK
reduced the refusal to "No autocomplete results for: <address>", identical to
a genuine miss, so nothing said the API was disabled rather than the address
unknown.

WHAT CHANGED BESIDES THE HOST. Text Search (New) returns formattedAddress AND
location in a single response, so this replaces the legacy two-call
autocomplete -> place-details sequence with one request. Half the latency in
the middle of a phone call, half the quota, and one fewer failure mode.

The Routes API (fares) is unaffected: routes.googleapis.com is already the
current product, so CabbyAgent still uses the SDK client for compute_route.

Every failure degrades to None. A live call must never crash over geocoding.
The API key is sent in the X-Goog-Api-Key header, never in the URL, and is
never logged.
"""
import api_budget
import logging

import requests
from signalwire.skills.google_maps.skill import _normalize_spoken_numbers

logger = logging.getLogger(__name__)

SEARCH_TEXT_URL = "https://places.googleapis.com/v1/places:searchText"

# Text Search (New) rejects a request with no field mask (400
# INVALID_ARGUMENT), and bills by the fields requested, so ask for exactly
# what a gift of a booking needs: something to say back, and somewhere to
# drive to.
FIELD_MASK = "places.formattedAddress,places.location,places.displayName"

# Matches the legacy client's bias radius, so destination search behaves the
# same as before for callers who were used to it.
BIAS_RADIUS_METERS = 50000.0

MAX_RESULTS = 3
TIMEOUT_SECONDS = 10


class PlacesClient:
    """Address and business lookup on Places API (New).

    Mirrors the shape of the SDK's GoogleMapsClient.validate_address so
    CabbyAgent can swap one for the other: returns
    {"address": str, "lat": float, "lng": float} or None.
    """

    def __init__(self, api_key):
        self.api_key = api_key

    def validate_address(self, input_text, bias_lat=None, bias_lng=None):
        if not self.api_key:
            # The caller (CabbyAgent) reports this to the visitor; saying it
            # again here per lookup would bury the boot warning under call
            # traffic, which is the failure this whole module exists to fix.
            return None

        # Speech-to-text writes street numbers as words ("ten sixty West
        # Addison"). The legacy client normalized these and losing it would
        # regress every voice lookup, so reuse the SDK's helper rather than
        # reimplement its number grammar.
        query = _normalize_spoken_numbers(input_text)

        body = {"textQuery": query, "maxResultCount": MAX_RESULTS}
        if bias_lat is not None and bias_lng is not None:
            # A destination search with a known pickup: "Walmart" should mean
            # the nearest one, so bias to the pickup and rank by distance.
            # locationBias (not locationRestriction) keeps a genuinely far
            # destination reachable.
            body["locationBias"] = {"circle": {
                "center": {"latitude": bias_lat, "longitude": bias_lng},
                "radius": BIAS_RADIUS_METERS}}
            body["rankPreference"] = "DISTANCE"

        if not api_budget.allow("google_maps"):
            return None
        try:
            resp = requests.post(
                SEARCH_TEXT_URL,
                headers={"Content-Type": "application/json",
                         "X-Goog-Api-Key": self.api_key,
                         "X-Goog-FieldMask": FIELD_MASK},
                json=body,
                timeout=TIMEOUT_SECONDS)
        except requests.exceptions.RequestException as exc:
            logger.warning("Places lookup could not reach Google: %s", exc)
            return None

        try:
            data = resp.json()
        except ValueError:
            logger.warning("Places lookup returned non-JSON (HTTP %s)",
                           resp.status_code)
            return None

        if resp.status_code != 200:
            # The whole point: say what Google said. A disabled API, a
            # referrer-restricted key and an over-quota project all land here
            # and all used to look like "address not found".
            err = data.get("error") or {}
            logger.warning(
                "Places lookup refused with HTTP %s %s: %s. Check that "
                "'Places API (New)' is enabled on the key's project, that "
                "billing is on, and that the key is not restricted to HTTP "
                "referrers (this call is server-side).",
                resp.status_code, err.get("status", ""), err.get("message", ""))
            return None

        places = data.get("places") or []
        if not places:
            logger.info("Places lookup found nothing for %r", query)
            return None

        top = places[0]
        location = top.get("location") or {}
        address = top.get("formattedAddress")
        lat, lng = location.get("latitude"), location.get("longitude")
        if not address or lat is None or lng is None:
            # A result missing either half cannot be driven to, so it is not a
            # usable match however confident the search was.
            logger.warning("Places result for %r lacked address or location",
                           query)
            return None
        return {"address": address, "lat": lat, "lng": lng}
