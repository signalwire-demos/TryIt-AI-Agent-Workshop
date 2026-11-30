#!/usr/bin/env python3
"""Give each workshop step a permanent inbound phone line on the house space.

    python -m scripts.provision_workshop_lines --list
    python -m scripts.provision_workshop_lines --app-url https://your.domain --dry-run
    python -m scripts.provision_workshop_lines --app-url https://your.domain
    python -m scripts.provision_workshop_lines --app-url https://new.domain --repoint

Moving the app to a new house space (new SIGNALWIRE_SPACE / _PROJECT_ID /
_TOKEN): the stored lines name numbers on the OLD space, so forget them first,
then provision on the new space, buying numbers if it has none:

    python -m scripts.provision_workshop_lines --reset
    python -m scripts.provision_workshop_lines --app-url https://your.domain \
        --steps all --buy --dry-run
    python -m scripts.provision_workshop_lines --app-url https://your.domain \
        --steps all --buy

--steps picks which workshop gets lines: current (hello/tool/skills/complete,
the default), staging (the /staging hybrid versions) or all.

Four numbers, one per step (hello / tool / skills / complete), routed to that
step's agent so anyone can dial in without logging in. Run once; the rows it
writes are what the step cards read from then on.

Two things this is careful about, both of which have burned this app before:

  1. It never repoints an existing line. The app is served on several domains,
     so the URL a line already points at will routinely differ from the one
     this process would derive. Rewriting on drift would mean the last host to
     run this silently steals four live phone numbers. Use --repoint to say you
     mean it.

  2. It refuses to bake an unstable host into a phone line. settings.app_url on
     a Replit preview boot is an ephemeral *.worf.replit.dev origin that dies
     with the process; four numbers pointed there are four dead numbers. Pass
     --app-url with the canonical public origin, or --force if you genuinely
     want an ephemeral one (useful only for a throwaway test).

Numbers are selected and routed, never released. Nothing is purchased unless
you pass --buy, and then only as many local numbers as the space is short
(--area-code to choose where). By default it picks the lowest-numbered
unassigned lines on the space; --numbers pins exact ones.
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
import workshop_lines  # noqa: E402
from config import Settings  # noqa: E402
from swx import provision  # noqa: E402


def _boot() -> Settings:
    """Settings with the SWML basic-auth pair materialized.

    Non-negotiable: the password is embedded in every URL written into the
    Space, and app_secrets generates+stores it when the env var is unset. Skip
    this and the lines get provisioned with a password that dies with this
    process, 401-ing every inbound call — the exact silent failure app_secrets
    was written to end.
    """
    settings = Settings.from_env()
    dbmod.init_db(settings.database_url)
    app_secrets.materialize(settings)
    return settings


def _redact(url: str | None) -> str:
    """Blank the SWML basic-auth password before printing. These URLs carry it
    in the userinfo, and this script's output lands in terminal scrollback and
    deploy logs."""
    if not url:
        return str(url)
    parts = urlsplit(url)
    if not parts.password:
        return url
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return f"{parts.scheme}://{parts.username}:***@{host}{parts.path}"


# A number reaches a Call Fabric resource only while its call_handler is
# "relay_script"; that — not calling_handler_resource_id — is what actually
# routes the call. Un-routing sets call_handler back to "laml_webhooks" but
# leaves the old resource id behind as a vestigial field the API will not
# clear (null and "" are both silently ignored on update). Keying "is this
# number in use?" off the id therefore strands every number that was ever
# un-routed, permanently outside the free pool.
_FABRIC_ROUTED = "relay_script"


def _routed_resource_id(number: dict) -> str | None:
    """The fabric resource this number actually reaches, or None."""
    if (number.get("call_handler") or "") != _FABRIC_ROUTED:
        return None
    return number.get("calling_handler_resource_id") or None


def _unassigned(creds: dict) -> list[str]:
    client = provision.client_for(creds)
    data = client.phone_numbers.list().get("data") or []
    return sorted(n["number"] for n in data if not _routed_resource_id(n))


def _prune(creds: dict, dry_run: bool) -> None:
    """Return strays to the free pool.

    A stray is a number routed to a showcase-workshop-*-line handler that is
    not the number recorded for that step. Earlier revisions of this script
    selected replacements from the unassigned pool on every run, so a second
    run left the previous number still routed to the same handler — reachable,
    unrecorded, and invisible on the step cards.

    Only ever touches numbers whose handler is one of the four line resources,
    and only ever un-routes: nothing is released, deleted, or repurchased.
    """
    client = provision.client_for(creds)
    line_names = {provision.workshop_line_name(s)
                  for s in workshop_lines.SLUGS + workshop_lines.STAGING_SLUGS}
    by_id = {r["id"]: (r.get("display_name") or r.get("name") or "")
             for r in (client.fabric.resources.list().get("data") or [])}
    keep = set(workshop_lines.stored_numbers().values())

    strays = []
    for n in client.phone_numbers.list().get("data") or []:
        rid = _routed_resource_id(n)
        if rid and by_id.get(rid) in line_names and n["number"] not in keep:
            strays.append((n["number"], n["id"], by_id[rid]))

    if not strays:
        print("no stray routes; every line handler is reached only by its "
              "recorded number")
        return
    print(f"stray routes to prune: {len(strays)}")
    for number, _, handler in sorted(strays):
        print(f"  {number}  was routed to {handler}")
    if dry_run:
        print("\ndry run: nothing changed")
        return
    print()
    for number, number_id, handler in sorted(strays):
        # call_handler alone: the API accepts it and stops routing to the
        # resource. It ignores attempts to null calling_handler_resource_id,
        # so that field keeps pointing at the old resource forever — harmless,
        # and _routed_resource_id() is written not to be fooled by it.
        client.phone_numbers.update(number_id, call_handler="laml_webhooks")
        print(f"  {number}  un-routed from {handler}")


def _buy(creds: dict, count: int, area_code: str | None, dry_run: bool) -> list:
    """Buy `count` local numbers on the house space; a dry run only finds them."""
    found = [n.get("phone_number") for n in
             provision.search_available(creds, area_code=area_code, limit=count)]
    found = [n for n in found if n]
    if len(found) < count:
        sys.exit(f"only {len(found)} local numbers available"
                 f"{' in area code ' + area_code if area_code else ''}; need {count}")
    if dry_run:
        for n in found:
            print(f"  would buy {n}")
        return found
    bought = []
    for n in found:
        bought.append(provision.purchase_number(creds, n)["e164"])
        print(f"  bought {bought[-1]}")
    return bought


def _canonical(settings, app_url: str | None, force: bool) -> str:
    url = (app_url or settings.app_url or "").rstrip("/")
    if not url:
        sys.exit("no --app-url and APP_URL is unset; refusing to guess the "
                 "public origin these lines should point at")
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        sys.exit(f"--app-url {url!r} has no hostname")
    probe = type("P", (), {"app_url": url})()
    if not Settings.stable_public_host.fget(probe) and not force:
        sys.exit(
            f"{host} is not a durable public host. A phone line pointed there "
            f"stops working when this process moves.\n"
            f"Pass --app-url with the canonical domain, or --force to accept it.")
    return url


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--app-url", help="canonical public origin the lines point at")
    ap.add_argument("--numbers", help="comma-separated E.164, one per step, in "
                                      "the order --steps lists them")
    ap.add_argument("--steps", choices=("current", "staging", "all"), default="current",
                    help="which workshop's steps get lines (default: current)")
    ap.add_argument("--buy", action="store_true",
                    help="buy local numbers for any step the space has no free "
                         "number for (costs money on the house space)")
    ap.add_argument("--area-code", help="area code for --buy (default: any)")
    ap.add_argument("--reset", action="store_true",
                    help="forget every stored line, e.g. after moving to a new "
                         "house space; touches nothing on any space")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    ap.add_argument("--repoint", action="store_true",
                    help="rewrite the callback URL of lines that already exist")
    ap.add_argument("--force", action="store_true",
                    help="allow an ephemeral/unstable --app-url")
    ap.add_argument("--list", action="store_true",
                    help="show provisioned lines and free numbers, then exit")
    ap.add_argument("--prune", action="store_true",
                    help="un-route numbers pointed at a line handler that are "
                         "NOT the recorded number for that step, returning them "
                         "to the free pool")
    args = ap.parse_args()

    settings = _boot()
    if args.reset:
        rows = workshop_lines.stored_rows()
        for r in rows:
            workshop_lines.forget(r["slug"])
            print(f"  forgot {r['slug']:<14} {r['e164']}")
        print(f"forgot {len(rows)} stored line(s); nothing on any space was changed")
        return
    creds = settings.house_creds
    if not creds:
        sys.exit("no house credentials (SIGNALWIRE_SPACE / _PROJECT_ID / _TOKEN); "
                 "these lines live on the app's own space")

    if args.list:
        rows = workshop_lines.stored_rows()
        print(f"provisioned lines: {len(rows)}")
        for r in rows:
            print(f"  {r['slug']:<14} {r['e164']:<14} -> {r['app_url']}")
        free = _unassigned(creds)
        print(f"\nunassigned numbers on {creds['space']}: {len(free)}")
        for n in free:
            print(f"  {n}")
        return

    if args.prune:
        _prune(creds, args.dry_run)
        return

    app_url = _canonical(settings, args.app_url, args.force)

    slugs = {"current": list(workshop_lines.SLUGS),
             "staging": list(workshop_lines.STAGING_SLUGS),
             "all": list(workshop_lines.SLUGS) + list(workshop_lines.STAGING_SLUGS),
             }[args.steps]
    existing = workshop_lines.stored_numbers()
    if args.numbers:
        chosen = [n.strip() for n in args.numbers.split(",") if n.strip()]
        if len(chosen) != len(slugs):
            sys.exit(f"--numbers needs exactly {len(slugs)} numbers "
                     f"({','.join(slugs)}), got {len(chosen)}")
    else:
        # A step that already HAS a line keeps it. Selecting purely from the
        # unassigned pool looks right on a first run and is badly wrong on the
        # second: the numbers provisioned last time are no longer unassigned,
        # so every step would silently migrate to a fresh number while the old
        # one stayed routed to the same handler. Only unprovisioned steps draw
        # from the pool.
        need = [s for s in slugs if s not in existing]
        free = [n for n in _unassigned(creds) if n not in set(existing.values())]
        short = len(need) - len(free)
        if short > 0 and not args.buy:
            sys.exit(f"need {len(need)} unassigned numbers on {creds['space']} "
                     f"for {', '.join(need) or 'nothing'}, found {len(free)}; "
                     f"free some, pass --numbers, or pass --buy to buy {short}")
        if short > 0:
            free += _buy(creds, short, args.area_code, args.dry_run)
        draw = iter(free)
        chosen = [existing.get(s) or next(draw) for s in slugs]
    print(f"space      {creds['space']}")
    print(f"app_url    {app_url}")
    print(f"repoint    {args.repoint}\n")
    for slug, e164 in zip(slugs, chosen):
        was = existing.get(slug)
        note = "" if not was else (" (already " + was + ")" if was != e164 else " (unchanged)")
        print(f"  {slug:<14} {e164}{note}")

    if args.dry_run:
        print("\ndry run: nothing changed")
        return

    print()
    for slug, e164 in zip(slugs, chosen):
        result = workshop_lines.provision_line(creds, slug, e164, settings,
                                               app_url, repoint=args.repoint)
        if result.get("created"):
            state = "created"
        elif result.get("repointed"):
            state = "repointed"
        else:
            state = "reused"
        print(f"  {slug:<14} {e164}  {state}  -> {_redact(result.get('current_url'))}")

    print("\ndone. /api/workshop/numbers serves these immediately; no restart "
          "needed.")


if __name__ == "__main__":
    main()
