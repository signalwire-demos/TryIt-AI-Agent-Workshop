"""Check a GOOGLE_MAPS_API_KEY against the exact endpoints Cabby uses.

Cabby needs TWO Google products enabled on the key's project, and they are
enabled separately:

  Places API (New)  -> every pickup and destination lookup
  Routes API        -> every fare quote

So geocoding can work while every fare still fails, or the reverse. This
checks both and prints Google's own status and error_message, because the
failure text a caller hears ("I couldn't find that address") is identical
whether the API is disabled or the address is genuinely unknown.

Cabby geocodes through experiences/cabby/places.py, which uses "Places API
(New)" directly. The SDK's GoogleMapsClient calls the LEGACY Places endpoints,
which a project with only the new API enabled refuses, so the legacy checks
below are informational only.

Usage:
    GOOGLE_MAPS_API_KEY=... python verify_google_maps_key.py

The key is read from the environment and never printed.
"""
import os
import sys

import requests

KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")
ADDRESS = os.getenv("TEST_ADDRESS", "1060 West Addison Street, Chicago, Illinois")

# Legacy GET endpoints. Cabby NO LONGER USES THESE -- experiences/cabby/
# places.py moved to Places API (New). They stay here as a diagnostic: if the
# new check passes and these fail, the key is correct and the project simply
# never enabled the old product, which is fine and expected.
CHECKS = [
    ("Places Autocomplete (legacy)",
     "https://maps.googleapis.com/maps/api/place/autocomplete/json",
     {"input": ADDRESS},
     "nothing any more (informational)"),
    ("Geocoding (legacy)",
     "https://maps.googleapis.com/maps/api/geocode/json",
     {"address": ADDRESS},
     "nothing any more (informational)"),
]

# Routes is a SEPARATE product from Places and is enabled separately, so
# geocoding can work while every fare quote fails. It is also a POST with the
# key in a header, so it cannot ride the GET loop above.
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"

HINTS = {
    "REQUEST_DENIED": "key rejected. Usually this API is not ENABLED on the "
                      "project, billing is off, or the key has HTTP-referrer "
                      "restrictions (which break server-side use -- Cabby "
                      "calls from the server, so use IP or no restriction).",
    "OVER_QUERY_LIMIT": "quota or billing cap reached.",
    "INVALID_REQUEST": "the request shape was wrong, not the key.",
    "ZERO_RESULTS": "key works. Google genuinely has no match for this input.",
}


def main():
    if not KEY:
        print("GOOGLE_MAPS_API_KEY is not set. Export it and re-run.")
        return 2
    print(f"key:     <{len(KEY)} chars, withheld>")
    print(f"address: {ADDRESS}\n")

    denied = []

    # Places API (New) Text Search: what Cabby actually geocodes with.
    try:
        pr = requests.post(
            "https://places.googleapis.com/v1/places:searchText",
            headers={"Content-Type": "application/json", "X-Goog-Api-Key": KEY,
                     "X-Goog-FieldMask": "places.formattedAddress,places.location"},
            json={"textQuery": ADDRESS, "maxResultCount": 3}, timeout=15)
        pdata = pr.json()
        if pr.status_code == 200:
            hits = pdata.get("places") or []
            print(f"{'PASS':6} {'Places API (New) searchText':32} {'OK':18} {len(hits)} result(s)")
            if hits:
                print(f"       resolved: {hits[0].get('formattedAddress')}")
            else:
                print("       key works; Google has no match for this address.")
        else:
            err = (pdata.get("error") or {})
            print(f"{'FAIL':6} {'Places API (New) searchText':32} HTTP {pr.status_code} "
                  f"{err.get('status','')}")
            print(f"       google says: {err.get('message', pr.text[:160])}")
            print("       -> enable 'Places API (New)' on this key's project. "
                  "This is the\n          one Cabby geocodes with; the legacy "
                  "'Places API' is no longer used.")
            denied.append(("Places API (New)", "every pickup and destination lookup"))
    except Exception as exc:
        print(f"  Places API (New)                 ERROR {exc}")
    print()

    for label, url, params, why in CHECKS:
        try:
            r = requests.get(url, params={**params, "key": KEY}, timeout=15)
            data = r.json()
        except Exception as exc:
            print(f"  {label:32} ERROR {exc}")
            continue
        status = data.get("status", "?")
        n = len(data.get("predictions") or data.get("results") or
                ([data["result"]] if data.get("result") else []))
        ok = status in ("OK", "ZERO_RESULTS")
        # Informational only. These are NOT appended to `denied`: Cabby moved
        # off the legacy product, so a refusal here is expected and harmless.
        # Reporting it as a blocker would send someone to enable an API that
        # nothing calls.
        print(f"{'ok' if ok else '--':6} {label:32} {status:18} {n} result(s)")
        if not ok:
            print("       not used by Cabby any more; safe to leave disabled.")
        print()

    # Routes API: what calculate_fare depends on.
    try:
        rr = requests.post(
            ROUTES_URL,
            headers={"Content-Type": "application/json", "X-Goog-Api-Key": KEY,
                     "X-Goog-FieldMask": "routes.distanceMeters,routes.duration"},
            json={"origin": {"location": {"latLng": {"latitude": 41.51, "longitude": -87.96}}},
                  "destination": {"location": {"latLng": {"latitude": 41.60, "longitude": -87.80}}},
                  "travelMode": "DRIVE"},
            timeout=15)
        rdata = rr.json()
        if rr.status_code == 200 and rdata.get("routes"):
            print(f"{'PASS':6} {'Routes API (computeRoutes)':32} {'OK':18} 1 route(s)\n")
        else:
            msg = (rdata.get("error") or {}).get("message", rr.text[:160])
            print(f"{'FAIL':6} {'Routes API (computeRoutes)':32} HTTP {rr.status_code}")
            print(f"       google says: {msg}")
            print("       -> enable 'Routes API'. It is a separate product from "
                  "Places, so\n          addresses can validate while every "
                  "fare quote still fails.\n")
            denied.append(("Routes API", "every fare quote (calculate_fare)"))
    except Exception as exc:
        print(f"  Routes API                       ERROR {exc}\n")

    if denied:
        print("Cabby is broken until these are enabled:")
        for label, why in denied:
            print(f"  - {label}: needed for {why}")
        print("\nEnable them at console.cloud.google.com > APIs & Services >\n"
              "Library, on the SAME project that issued this key. Cabby uses\n"
              "'Places API (New)' and 'Routes API'; the legacy 'Places API'\n"
              "is not needed.")
        return 1

    print("All endpoints Cabby uses are working with this key.")
    print("If a live call still fails, the deployment has not picked the key\n"
          "up: it is read once in CabbyAgent.__init__, so the app must be\n"
          "RESTARTED after setting the variable.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
