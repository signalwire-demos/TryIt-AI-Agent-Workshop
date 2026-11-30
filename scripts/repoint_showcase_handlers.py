#!/usr/bin/env python3
"""Repoint every showcase demo handler at the canonical public origin.

    APP_URL=https://tryit.signalwire.com SWML_BASIC_AUTH_PASSWORD=... \
        python -m scripts.repoint_showcase_handlers --dry-run
    APP_URL=... SWML_BASIC_AUTH_PASSWORD=... python -m scripts.repoint_showcase_handlers

WHY this exists: ensure_handler() rewrites a resource's target URL whenever it
differs from what the CURRENT process would produce, and the app is served on
several origins. Anyone who opens the dev workspace and loads a page that mints
a token silently repoints the live demos at an ephemeral *.worf.replit.dev
host; a cloudflared session does the same with a tunnel that dies on exit.

The symptom is not an error. The Fabric address still resolves, the call still
connects, and the platform then fetches SWML from a host that is gone or
answers 401 -- so the caller hears "Connecting you to the drive-thru ordering
demo now" and then nothing at all. That is what this repairs.

Refuses to run behind an unstable origin, so it cannot itself become the
process that breaks them.
"""
import argparse
import os
import sys
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

import app_secrets  # noqa: E402
import db as dbmod  # noqa: E402
from config import Settings  # noqa: E402
from swx import provision  # noqa: E402

# Every non-workshop showcase handler. The workshop's own handlers are managed
# by scripts/provision_workshop_lines.py and deliberately not touched here.
KEYS = ("concierge", "guacamole", "ginos", "bobbys", "afterhours", "cabby",
        "sidecar", "sidecar_customer", "assistant_live", "cinebot",
        "housecall", "penny")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="print what each handler points at, change nothing")
    ap.add_argument("--keys", help="comma-separated subset of handler keys")
    args = ap.parse_args()

    settings = Settings.from_env()
    dbmod.init_db(settings.database_url)
    # Materialize the SWML pair the same way the app does: the password is
    # embedded in every URL written into the Space, so a generated-per-process
    # one would 401 every inbound fetch.
    app_secrets.materialize(settings)

    if not settings.app_url:
        sys.exit("APP_URL is unset; refusing to guess the origin these "
                 "handlers should point at")
    if not settings.stable_public_host:
        host = urlsplit(settings.app_url).hostname
        sys.exit(f"{host} is not a durable public host. Pointing shared "
                 f"handlers there is exactly the bug this script repairs.\n"
                 f"Set APP_URL to the canonical domain and re-run.")
    creds = settings.house_creds
    if not creds:
        sys.exit("no house credentials (SIGNALWIRE_SPACE / _PROJECT_ID / _TOKEN)")

    keys = ([k.strip() for k in args.keys.split(",") if k.strip()]
            if args.keys else list(KEYS))

    client = provision.client_for(creds)
    current = {}
    for r in (client.fabric.resources.list().get("data") or []):
        name = r.get("display_name") or r.get("name") or ""
        url = (r.get("swml_webhook") or {}).get("primary_request_url") or ""
        current[name] = urlsplit(url).hostname or ""

    target_host = urlsplit(settings.app_url).hostname
    print(f"space   {creds['space']}")
    print(f"target  {settings.app_url}\n")
    for key in keys:
        was = current.get(provision.handler_name(key), "(absent)")
        mark = "ok" if was == target_host else "REPOINT"
        print(f"  {key:18} {mark:8} was {was}")

    if args.dry_run:
        print("\ndry run: nothing changed")
        return

    print()
    for key in keys:
        try:
            reg = provision.ensure_handler(creds, key, settings)
            print(f"  {key:18} -> {reg['address']}")
        except Exception as e:  # noqa: BLE001 -- report and continue
            print(f"  {key:18} ERROR {type(e).__name__}: {e}")

    print("\ndone. Browser calls resolve these on every mint; no restart needed.")


if __name__ == "__main__":
    main()
