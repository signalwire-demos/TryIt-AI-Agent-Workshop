"""Dedicated inbound PSTN lines for the four workshop steps.

One number per step (hello / tool / skills / complete), living on the app's own
(house) space and routed to that step's agent. They are what makes the step
cards dialable without a login — inbound is never login-gated, so a visitor who
has connected nothing can still call in and talk to any version.

WHY these are pinned in the database rather than read from an env var:
WORKSHOP_STEP_NUMBERS existed for this and was simply never set, so every card
fell back to a "no number connected" state for the entire life of the
deployment. A row written by the provisioning script cannot be forgotten the
way an env var can. An explicitly set WORKSHOP_STEP_NUMBERS still wins, so a
deployment that already manages these externally is unaffected.

WHY the target URL is pinned with them: the app is served on several domains.
The generic handler path repoints a resource whenever its URL differs from what
the current process would write, which here would mean whichever process booted
last silently redirects four live phone numbers at its own — possibly
ephemeral — hostname. Provisioning records the canonical origin it used and
ensure_workshop_line() will not change it without an explicit repoint.
"""
import logging
import time
from urllib.parse import urlsplit

import db as dbmod
from swx import provision

log = logging.getLogger(__name__)

SLUGS = ("hello", "tool", "skills", "complete")
# The /staging workshop's hybrid versions (experiences/workshop_staging).
STAGING_SLUGS = ("staging-hello", "staging-tools", "staging-knowledge", "staging-complete")


def stored_numbers() -> dict:
    """{slug: e164} for every provisioned line, or {} when none exist.

    Read on the request path (/api/workshop/numbers), so it stays a single
    indexed scan of a four-row table and never raises: a workshop that cannot
    reach its own database should degrade to browser calling, not 500.
    """
    if dbmod.SessionLocal is None:
        return {}
    from models import WorkshopLine
    session = dbmod.SessionLocal()
    try:
        return {r.slug: r.e164 for r in session.query(WorkshopLine).all()}
    except Exception:  # noqa: BLE001 -- inbound must degrade, never fail
        log.exception("could not read workshop_lines; falling back to no lines")
        return {}
    finally:
        session.close()


def stored_rows() -> list:
    """Full line records for the admin/provisioning views (slug, number,
    resource, and the canonical origin each line points at)."""
    if dbmod.SessionLocal is None:
        return []
    from models import WorkshopLine
    session = dbmod.SessionLocal()
    try:
        return [{"slug": r.slug, "e164": r.e164, "resource_id": r.resource_id,
                 "app_url": r.app_url, "created_at": r.created_at}
                for r in session.query(WorkshopLine).order_by(WorkshopLine.slug).all()]
    finally:
        session.close()


def record(slug: str, e164: str, resource_id: str, app_url: str) -> None:
    """Upsert one provisioned line. Keyed on slug, so re-provisioning a step
    replaces its row rather than accumulating duplicates."""
    from models import WorkshopLine
    session = dbmod.SessionLocal()
    try:
        row = session.get(WorkshopLine, slug)
        if row:
            row.e164 = e164
            row.resource_id = resource_id
            row.app_url = app_url
        else:
            session.add(WorkshopLine(slug=slug, e164=e164,
                                     resource_id=resource_id, app_url=app_url))
        session.commit()
    finally:
        session.close()
    # Provisioning just changed what the space says; don't serve a stale walk.
    forget_discovered()


def forget(slug: str) -> bool:
    """Drop a line's row. Does NOT touch the SignalWire resource or release the
    number — deprovisioning a live phone line is an operator decision made in
    the Space, not a side effect of editing this table."""
    from models import WorkshopLine
    session = dbmod.SessionLocal()
    try:
        row = session.get(WorkshopLine, slug)
        if not row:
            return False
        session.delete(row)
        session.commit()
        return True
    finally:
        session.close()


# Discovery result cache: (space, expires_at, {slug: e164}).
# /api/workshop/numbers is polled by every page load, so an uncached space walk
# would put two REST calls on the house space per visitor per load. A hit is
# held longer than a miss: once the lines are found they effectively never
# move, whereas a miss is what an operator is actively fixing and should clear
# on its own within a minute.
#
# Keyed on the space because moving house spaces is the whole reason this
# function exists (2026-10-13: demo -> workshops), and a cache that answered
# for the old one would reintroduce the fault in a subtler form.
_DISCOVERY_TTL_HIT_SECONDS = 600
_DISCOVERY_TTL_MISS_SECONDS = 60
_discovery_cache: tuple[str, float, dict] = ("", 0.0, {})


def forget_discovered() -> None:
    """Drop the discovery cache so the next read re-walks the space.

    Called after provisioning writes a line, and available to tests — nothing
    else should need it, since the TTL is what keeps a live move visible.
    """
    global _discovery_cache
    _discovery_cache = ("", 0.0, {})


def discovered_numbers(settings) -> dict:
    """{slug: e164} read back from the house space, or {} when it can't be.

    Never raises: this sits on the request path for every page load, and a
    space that is slow or down must degrade to "no numbers", never to a 500.
    """
    global _discovery_cache
    creds = settings.house_creds
    if creds is None:
        return {}
    space, expires_at, cached = _discovery_cache
    now = time.monotonic()
    if space == creds["space"] and now < expires_at:
        return cached
    try:
        found = provision.discover_workshop_lines(creds, SLUGS)
    except Exception:  # noqa: BLE001 -- inbound must degrade, never fail
        log.exception("could not read workshop lines from %s; serving none",
                      creds["space"])
        found = {}
    ttl = _DISCOVERY_TTL_HIT_SECONDS if found else _DISCOVERY_TTL_MISS_SECONDS
    _discovery_cache = (creds["space"], now + ttl, found)
    if found:
        log.info("discovered %d workshop line(s) on %s: %s",
                 len(found), creds["space"],
                 ", ".join(f"{s}={n}" for s, n in sorted(found.items())))
    return found


def effective_numbers(settings) -> dict:
    """The step->number map the UI should render.

    Precedence mirrors app_secrets: an operator-set env var (parsed into
    settings.step_numbers at boot) wins outright; then the provisioned rows;
    then what the house space itself says is routed. Never merged — a
    half-env, half-database map would be impossible to reason about when a
    number moves.

    The space is last because the first two are deliberate statements of
    intent and this one is an observation. It exists because BOTH of the
    others are per-environment and have silently emptied the step cards in
    production: the env var is one hand-typed JSON string, and these rows live
    in whichever database the process booted against — which is not the same
    database on a developer machine and in production. The space is the same
    from everywhere, so a correctly provisioned workshop now renders its
    numbers even when neither of the other two made it to prod.
    """
    return settings.step_numbers or stored_numbers() or discovered_numbers(settings)


def origin_of(url: str) -> str:
    """The bare scheme://host[:port] of a handler URL, dropping the SWML
    basic-auth userinfo so no password is written to the database."""
    if not url:
        return ""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return f"{parts.scheme}://{host}" if host else ""


def provision_line(creds: dict, slug: str, e164: str, settings,
                   app_url: str, repoint: bool = False) -> dict:
    """Ensure the handler for `slug`, route `e164` to it, and remember both.

    Idempotent: re-running against an already-provisioned step re-asserts the
    phone route (a 409/422 from SignalWire means "already routed there", which
    assign_number_to_resource treats as success) and rewrites the row.

    The row records the origin the line ACTUALLY points at, read back from the
    resource — not the `app_url` that was requested. Without a repoint those
    differ every time this is run from a host other than the canonical one, and
    a row claiming an origin the line does not use is worse than no row: it is
    the exact thing an operator would consult to answer "where do these
    numbers go?".
    """
    ensured = provision.ensure_workshop_line(creds, slug, settings,
                                             app_url=app_url, repoint=repoint)
    client = provision.client_for(creds)
    provision.assign_number_to_resource(client, ensured["resource_id"], e164)
    record(slug, e164, ensured["resource_id"],
           origin_of(ensured.get("current_url") or "") or app_url)
    return ensured
