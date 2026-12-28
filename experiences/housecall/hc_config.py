"""Configuration for the HouseCall real estate agent (showcase port).

Upstream reads a .env with unprefixed names (AGENT_NAME, AGENT_PHONE, ...).
In the showcase every demo shares one process environment, so each setting
takes a HOUSECALL_ prefix and nothing here can collide with another demo.
The showcase loads .env once in main.py; this module never calls load_dotenv.

AGENT_PHONE and SIGNALWIRE_PHONE_NUMBER are deliberately unset by default: on
a public demo they would let any visitor trigger a live PSTN transfer or an
SMS from the house number. Unset, transfer_to_agent falls back to scheduling
a callback (upstream's own fallback) and no confirmation text is sent.
"""

import os


def _env(name, default=""):
    return os.getenv(f"HOUSECALL_{name}", default)


def _flag(name, default="false"):
    return _env(name, default).lower() in ("true", "1", "yes")


# SignalWire (SMS confirmations only -- see module docstring)
SIGNALWIRE_PHONE_NUMBER = _env("SIGNALWIRE_PHONE_NUMBER")

# Real Estate Agent
AGENT_NAME = _env("AGENT_NAME", "Morgan Reyes")
AGENT_PHONE = _env("AGENT_PHONE")
MARKET_AREA = _env("MARKET_AREA", "Greater Austin")

# Trestle Enrichment (opt-in; reverse-phone lookups of real callers only)
TRESTLE_API_KEY = _env("TRESTLE_API_KEY")
TRESTLE_BASE_URL = _env("TRESTLE_BASE_URL", "https://api.trestleiq.com/3.2")
TRESTLE_ENRICHMENT_ENABLED = _flag("TRESTLE_ENRICHMENT_ENABLED")

# Google Maps (geocoding for api_clients.geocode_address)
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")

# Enrichment TTL
TTL_ENRICHMENT_DAYS = int(_env("TTL_ENRICHMENT_DAYS", "90"))

# AI
AI_TOP_P = float(_env("AI_TOP_P", "0.5"))
AI_TEMPERATURE = float(_env("AI_TEMPERATURE", "0.5"))

# App
MOCK_DELAYS = _flag("MOCK_DELAYS")
SEED_PROPERTIES = _flag("SEED_PROPERTIES", "true")
