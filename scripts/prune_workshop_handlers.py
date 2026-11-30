#!/usr/bin/env python3
"""Remove leftover showcase handlers from the house space.

    python -m scripts.prune_workshop_handlers              # dry run: list only
    python -m scripts.prune_workshop_handlers --delete     # delete what it listed

Two kinds of leftover, both safe to remove once the shared-handler change is
deployed:

  1. Per-session workshop handlers, showcase-workshop-{step}-{8 chars}. Browser
     calls on the house space used to create one per visitor per step and
     nothing deleted them. Each one's URL also holds that visitor's full
     session cookie value (?sid=...), so they should not be kept even as
     history. The app now uses one shared showcase-workshop-{step} per step.

  2. Same-name duplicates. An older provisioning path read only the first page
     of webhooks, decided a handler on a later page was missing, and created
     another with the same name. provision._find_webhook uses the FIRST match
     in listing order, so that one is kept and the rest are unreachable.

What it never touches:
  - anything without the showcase- prefix;
  - any resource a phone number is routed to (the workshop -line handlers and
    anything else answering a real number), whatever its name;
  - the copy of a duplicated name the app actually resolves;
  - per-session handlers younger than --min-age-hours (default 1), so a call
    placed just before the deploy is not cut off mid-setup.

Run it with the house space's credentials (the Replit Shell has them). Output
never prints a URL's userinfo or query, which carry the SWML password and the
session id respectively.
"""
import argparse
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from config import Settings  # noqa: E402
from swx import provision  # noqa: E402

# secrets.token_urlsafe alphabet: sessions.new_session_id() is token_urlsafe(32)
# and the old handler name took its first 8 characters.
_SESSION_SUFFIX = re.compile(r"[A-Za-z0-9_-]{8}")


def _workshop_slugs() -> set[str]:
    from routes.workshop_setup import VALID_ROUTES
    return set(VALID_ROUTES)


def session_scoped_slug(name: str, slugs: set[str]) -> str | None:
    """The step slug if `name` is an old per-session handler, else None."""
    prefix = provision.handler_name("workshop-")
    if not name.startswith(prefix):
        return None
    rest = name[len(prefix):]
    if rest in slugs:
        return None  # the shared handler itself
    for slug in slugs:
        head = f"{slug}-"
        if not rest.startswith(head):
            continue
        suffix = rest[len(head):]
        if suffix == provision.WORKSHOP_LINE_SUFFIX.lstrip("-"):
            return None
        if _SESSION_SUFFIX.fullmatch(suffix) and rest not in slugs:
            return slug
    return None


def _created(h: dict) -> datetime | None:
    raw = h.get("created_at") or (h.get("swml_webhook") or {}).get("created_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None


def _url(h: dict) -> str | None:
    return ((h.get("swml_webhook") or {}).get("primary_request_url")
            or h.get("primary_request_url"))


def plan(webhooks: list[dict], routed_ids: set[str], slugs: set[str],
         min_age: timedelta, now: datetime | None = None) -> tuple[list, list]:
    """(to_delete, kept_notes). Pure, so the selection rules are testable
    without a space. Each to_delete entry is (resource, reason)."""
    now = now or datetime.now(timezone.utc)
    to_delete, kept = [], []
    by_name = defaultdict(list)
    for h in webhooks:
        name = h.get("display_name") or h.get("name") or ""
        if not name.startswith(provision.HANDLER_PREFIX):
            continue
        if h["id"] in routed_ids:
            kept.append((h, "a phone number is routed to it"))
            continue
        if session_scoped_slug(name, slugs):
            created = _created(h)
            if created and now - created < min_age:
                kept.append((h, f"per-session but younger than {min_age}"))
            else:
                to_delete.append((h, "per-session workshop handler"))
            continue
        by_name[name].append(h)
    for name, group in by_name.items():
        # Listing order is what provision._find_webhook resolves, so the first
        # is the live one. Any routed copy was already set aside above.
        for h in group[1:]:
            to_delete.append((h, f"duplicate of {group[0]['id']} (the one in use)"))
    return to_delete, kept


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--delete", action="store_true",
                    help="delete the listed resources (default: list only)")
    ap.add_argument("--min-age-hours", type=float, default=1.0,
                    help="skip per-session handlers younger than this (default 1)")
    args = ap.parse_args(argv)

    creds = Settings.from_env().house_creds
    if not creds:
        print("No house space credentials (SIGNALWIRE_SPACE / _PROJECT_ID / _TOKEN).",
              file=sys.stderr)
        return 2
    client = provision.client_for(creds)

    webhooks = list(provision._iter_webhooks(client))
    routed = {n.get("calling_handler_resource_id")
              for n in provision._iter_owned_numbers(client)} - {None}
    to_delete, kept = plan(webhooks, routed, _workshop_slugs(),
                           timedelta(hours=args.min_age_hours))

    print(f"space: {creds['space']}  webhooks: {len(webhooks)}  "
          f"routed to numbers: {len(routed)}")
    for h, why in kept:
        print(f"  keep    {h['id']}  {h.get('display_name') or h.get('name')}  ({why})")
    for h, why in to_delete:
        print(f"  {'delete' if args.delete else 'would delete'}  {h['id']}  "
              f"{h.get('display_name') or h.get('name')}  "
              f"-> {provision._redact_userinfo(_url(h))}  ({why})")
    print(f"{len(to_delete)} to delete, {len(kept)} showcase handlers explicitly kept.")

    if not args.delete:
        print("Dry run. Re-run with --delete to remove them.")
        return 0
    failed = 0
    for h, _why in to_delete:
        try:
            client.fabric.swml_webhooks.delete(h["id"])
        except Exception as e:  # noqa: BLE001 -- keep going, report at the end
            failed += 1
            print(f"  FAILED  {h['id']}: {type(e).__name__}", file=sys.stderr)
    print(f"deleted {len(to_delete) - failed}, failed {failed}.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
