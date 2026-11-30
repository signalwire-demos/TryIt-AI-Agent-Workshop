"""Provision the VISITOR's own SignalWire space with a showcase demo handler.

Ported from the SDK Workshop's step12_rest_demo.py (_client / _authed_url /
_find_swml_webhook / ensure_agent_handler / assign_number_to_agent), stripped
of the workshop's file/process/session caching layers and its `sid` query
param (this app has no equivalent per-call session stamping requirement).

Security bindings (non-negotiable):
  - Every resource this module touches is named `showcase-{key}` via
    handler_name(); nothing else is ever read, created, updated, or deleted.
  - Numbers are only ever looked up and assigned, never purchased.
  - The visitor's token lives only in the `creds` dict handed in by the
    caller (session memory) and is never logged or included in any
    exception message raised from here.
"""
import base64
import json
import logging
import time
from urllib.parse import parse_qs, quote, urlsplit, urlunsplit

import requests
from signalwire.rest.client import RestClient

log = logging.getLogger(__name__)

from experiences import registry

HANDLER_PREFIX = "showcase-"

# Resolved Call Fabric addresses of provisioned handlers, keyed by bare agent
# name (e.g. "sidecar_customer"). Written at token-mint time by
# routes/api.py::get_token from ensure_handler's return value, and read by
# agents whose SWML `connect`s to a peer on the same space -- see
# experiences/sidecar/agent.py::_customer_destination.
#
# WHY an agent cannot just derive its peer's address: real addresses carry a
# generated slug (/public/showcase-sidecar_customer-hygcb), so the name-derived
# guess (/public/showcase-sidecar_customer) is only ever a fallback. On a space
# that has run an older provisioning path that guess can even RESOLVE, to a
# stale duplicate that cannot answer -- so the resolved address has to be
# published here explicitly.
#
# Deliberately never populated at startup: nothing here should make a network
# call before a visitor asks for a call. Process-local, like the rest of this
# app's session state (see .replit on why it must stay single-process).
handler_registry: dict[str, dict] = {}


class NumberNotFoundError(ValueError):
    """The requested E.164 number is not on the visitor's space.

    The message is visitor-facing (routes return it verbatim as a 400)
    and never contains credentials.
    """


def client_for(creds: dict) -> RestClient:
    return RestClient(project=creds["project_id"], token=creds["token"], host=creds["space"])


def handler_name(key: str) -> str:
    return f"{HANDLER_PREFIX}{key}"


def authed_url(settings, path: str) -> str:
    """Public URL for `path`, with SWML basic auth embedded in the userinfo.

    SignalWire fetches this URL directly, so the credentials the agent
    routes expect must ride along in the URL itself (matches the workshop's
    _authed_url). `path` is
    caller-supplied verbatim (e.g. "/agents/ginos" or
    "/agents/workshop/complete") so both agent handlers and the workshop
    handler share this one URL builder.
    """
    if not settings.app_url:
        raise RuntimeError("settings.app_url is not configured")
    user = quote(settings.swml_auth_user or "", safe="")
    pw = quote(settings.swml_auth_password or "", safe="")
    parts = urlsplit(settings.app_url)
    netloc = f"{user}:{pw}@{parts.hostname}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, path, "", ""))


# A walk that never terminates would hammer the API from inside a visitor's
# token mint, so the page count is capped. 161 webhooks is 4 pages; 100 pages
# is 5000 resources, far past anything real.
_MAX_LISTING_PAGES = 100


def _iter_webhooks(client):
    """Every SWML webhook on the space, across ALL pages.

    The collection is CURSOR-paginated: each response carries `links.next`, and
    asking for `page_number>0` without that link's `page_token` is rejected 422
    `page_token_required_for_next_page`. The SDK builds request URLs as
    `base_url + path` (signalwire/rest/_base.py:47), so `links.next` cannot be
    handed back verbatim -- its query params are re-extracted and passed
    through `list(**params)` instead.
    """
    params: dict = {}
    for _ in range(_MAX_LISTING_PAGES):
        page = client.fabric.swml_webhooks.list(**params)
        yield from page.get("data") or []
        next_url = (page.get("links") or {}).get("next")
        if not next_url:
            return
        query = parse_qs(urlsplit(next_url).query)
        params = {k: v[0] for k, v in query.items()
                  if k in ("page_number", "page_size", "page_token")}
        if not params.get("page_token"):
            return  # no cursor to advance with; stop rather than re-read page 0
    log.warning("stopped walking swml_webhooks after %d pages", _MAX_LISTING_PAGES)


def _find_webhook(client, name: str):
    """Return (resource_id, primary_request_url) for a SWML webhook named
    `name`, or (None, None) when no such resource exists yet.

    WHY match both name and display_name: the API takes 'name' on create
    but surfaces the value as 'display_name' on the way back out.

    WHY every page is read: the API caps a page at 50. Reading only the first
    page, any handler on a later page looks MISSING once the space passes 50
    webhooks, so _ensure_handler_with_client takes its create branch and mints
    a duplicate under the same display_name, with a fresh address slug,
    stranding the original. Each duplicate pushes another handler off page
    one, so the fault feeds itself. That is the "stale duplicate that resolves
    but cannot answer" hazard the handler_registry docstring above warns about.
    """
    matches = [
        (h["id"], (h.get("swml_webhook") or {}).get("primary_request_url")
         or h.get("primary_request_url"))
        for h in _iter_webhooks(client)
        if name in (h.get("name"), h.get("display_name"))
    ]
    if not matches:
        return None, None
    if len(matches) > 1:
        # Deliberately not an exception: duplicates ALREADY exist for most
        # demos, so raising here would take every one of them down. First match
        # wins, exactly as before -- but loudly, because the silent pick is
        # what let this run unnoticed. Pruning the strays is an operator's call.
        log.warning(
            "%s resolves to %d resources (%s); using %s. The extras are "
            "unreachable duplicates -- prune them on the space.",
            name, len(matches), ", ".join(m[0] for m in matches), matches[0][0])
    return matches[0]


def _redact_userinfo(url: str) -> str:
    """Host+path only. These URLs carry the SWML basic-auth password in the
    userinfo and this module's output reaches logs (see the security bindings
    at the top of this file)."""
    if not url:
        return "(unset)"
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host += f":{parts.port}"
    return f"{host}{parts.path}" if host else "(unparseable)"


def _resolved(client, resource_id: str, prefer_video: bool) -> dict:
    """The dial address + address id for an existing resource, unchanged."""
    addrs = client.fabric.swml_webhooks.list_addresses(resource_id)
    addr = addrs["data"][0]
    return {"resource_id": resource_id, "address_id": addr.get("id"),
            "address": _resolve_address(addr["channels"], prefer_video,
                                        addr.get("name") or "")}


def _without_channel(address: str) -> str:
    """The address with any `channel=` query param dropped, other params kept.

    `?channel=audio` PINS the leg to audio. A Fabric swml_webhook address only
    ever advertises an audio channel (channels=["audio"]), and the REST API
    that creates one has no field to change that — `used_for` takes only
    "calling"/"messaging".
    That is not the constraint it looks like: dialing the BARE address lets
    the platform negotiate video with a browser that offers it, which is how
    every other showcase video demo reaches its agent.
    """
    if not address:
        return address
    base, sep, query = address.partition("?")
    if not sep:
        return address
    kept = [p for p in query.split("&") if p and not p.startswith("channel=")]
    return f"{base}?{'&'.join(kept)}" if kept else base


def _resolve_address(channels: dict, prefer_video: bool, name: str = "") -> str:
    """Pick the dial address for the channel this experience wants.

    `prefer_video` is set for every experience the registry marks
    `video: True` and for the workshop's video-channel slug. A swml_webhook
    address never has a `video` key, so looking for one falls through to the
    audio address and hands the browser `?channel=audio`. That pins the leg to
    audio before the SDK's `video: true` gets a say: the AI's avatar has
    nowhere to render, vision has nothing to look at, and enable_vision and
    video_talking_file are unreachable.

    A video experience therefore dials the bare address.
    """
    if prefer_video:
        return channels.get("video") or _without_channel(channels.get("audio"))
    return channels.get("audio") or channels.get("video")


def _ensure_handler_with_client(client, name: str, target_url: str, prefer_video: bool,
                                allow_repoint: bool = True) -> dict:
    """Find-or-create-or-update the `name` SWML webhook resource on
    `client`'s space, then resolve its dial address + address id.
    Idempotent: a second call against an already-current resource neither
    creates nor updates.

    `allow_repoint=False` keeps an EXISTING resource's URL exactly as it is.
    Callers pass settings.stable_public_host here, which makes the rule: a
    process running behind an ephemeral origin may create a handler that does
    not exist yet, but may never steal one that does.

    Without that rule this function is a footgun with no error path. It
    rewrites the URL whenever it differs from what the current process would
    produce, and the app is served on several origins. Anyone who opens the
    dev workspace and loads a page that mints a token would repoint every
    live demo at their own *.worf.replit.dev preview, and a cloudflared
    session would do the same with a tunnel that dies on exit. Nothing fails
    loudly: the Fabric address still resolves and the call still connects,
    then the platform fetches SWML from a host that is gone, and the caller
    hears the handoff line followed by silence.
    """
    resource_id, current_url = _find_webhook(client, name)
    if resource_id:
        if current_url != target_url:
            if not allow_repoint:
                log.warning(
                    "refusing to repoint %s at an ephemeral origin: it stays "
                    "on %s. Provisioning from a preview or tunnel must not "
                    "steal a shared handler; run with APP_URL set to the "
                    "canonical domain to move it deliberately.",
                    name, _redact_userinfo(current_url))
                return _resolved(client, resource_id, prefer_video)
            client.fabric.swml_webhooks.update(
                resource_id,
                name=name,
                used_for="calling",
                primary_request_url=target_url,
                primary_request_method="POST",
            )
    else:
        created = client.fabric.swml_webhooks.create(
            name=name,
            used_for="calling",
            primary_request_url=target_url,
            primary_request_method="POST",
        )
        resource_id = created["id"]

    addrs = client.fabric.swml_webhooks.list_addresses(resource_id)
    addr = addrs["data"][0]
    address = _resolve_address(addr["channels"], prefer_video,
                               addr.get("name") or name)
    return {"resource_id": resource_id, "address_id": addr.get("id"), "address": address}


def ensure_handler(creds: dict, key: str, settings, query: str | None = None,
                   name_suffix: str | None = None) -> dict:
    """`query`, when given, is appended to the handler's target URL verbatim
    (e.g. "tree=pharmacy") -- Pathfinder uses this to stamp the visitor's
    chosen tree into showcase-pathfinder_ivr's SWML URL, since that resource
    has no per-job_id equivalent the way the navigator does. NOTE: one
    resource per name per Space, so two concurrent runs sharing a name share
    its URL and the last-provisioned query wins. `name_suffix` gives each
    query its own resource (showcase-pathfinder_ivr-pharmacy), whose URL then
    never changes -- Pathfinder uses it on the shared house space, where
    concurrent anonymous visitors would otherwise swap each other's trees.
    """
    entry = registry.get(key)
    prefer_video = bool(entry and entry.get("video"))
    client = client_for(creds)
    name = handler_name(key) + (f"-{name_suffix}" if name_suffix else "")
    target_url = authed_url(settings, f"/agents/{key}")
    if query:
        target_url += f"?{query}"
    return _ensure_handler_with_client(
        client, name, target_url, prefer_video,
        allow_repoint=settings.stable_public_host)


def ensure_workshop_handler(creds: dict, slug: str, settings, session_id: str,
                            shared_space: bool = False) -> dict:
    """Find-or-create-or-update the showcase-workshop-{slug} SWML webhook on
    the visitor's space, stamping the workshop session id into the SWML
    callback URL as a query param. Bypasses the experiences registry (the
    workshop handler has no registry entry); video is only preferred for the
    `complete` slug, matching the workshop's own grand-finale video call.

    shared_space: on the app's HOUSE space many anonymous sessions coexist,
    so the handler there is ONE per step, shared by every visitor, and its URL
    carries no session at all. The browser dial already sends the session as
    userVariables.showcase_session_id (workshop.html voice orb, call-widget.js,
    help-call.js), which WorkshopStampMixin.on_swml_request falls back to when
    the URL has no ?sid=. A constant URL means a mint never repoints it, so
    concurrent visitors cannot cross-wire each other's event streams.

    WHY not one handler per session (the old shape, showcase-workshop-hello-
    {sid[:8]}?sid={sid}): nothing ever deleted them, so the house space grew
    one resource per visitor per step, every mint's _iter_webhooks walk grew
    with it, and each URL stored a visitor's full session cookie value on the
    space indefinitely. scripts/prune_workshop_handlers.py removes those.

    A visitor's OWN space keeps the stable name AND the ?sid= query: the
    number wizard (routes/workshop_setup.py) routes a phone number to this
    same handler, and a PSTN call has no userVariables to carry the session.
    """
    client = client_for(creds)
    name = handler_name(f"workshop-{slug}")
    target_url = authed_url(settings, f"/agents/workshop/{slug}")
    if not shared_space:
        target_url += f"?sid={session_id}"
    # The video channel is now its own agent and its own resource, so the
    # video preference follows the slug that actually carries video. Matching
    # on "complete" would silently stop preferring video the moment the browser
    # started dialling "complete-video", handing it ?channel=audio again and
    # re-blacking the avatar this function's docstring exists to explain.
    prefer_video = slug.endswith("-video")
    # Both the shared house handler and a visitor's own-space handler are
    # stable names, so both are as stealable as any showcase handler.
    return _ensure_handler_with_client(
        client, name, target_url, prefer_video,
        allow_repoint=settings.stable_public_host)


WORKSHOP_LINE_SUFFIX = "-line"


def workshop_line_name(slug: str) -> str:
    """Resource name for a step's dedicated inbound PSTN line.

    Deliberately NOT the same resource as the browser-call handler. Browser
    calls find-or-create showcase-workshop-hello on every mint, and on a
    visitor's own space repoint it to their ?sid=; a dedicated line must
    survive every one of those mints untouched. A distinct name is
    what guarantees that — no code path other than this one ever writes to it.
    """
    return handler_name(f"workshop-{slug}{WORKSHOP_LINE_SUFFIX}")


def workshop_line_url(settings, slug: str, app_url: str | None = None) -> str:
    """The SWML callback a dedicated line points at.

    No `?sid=`: an inbound PSTN caller has no browser session to correlate to,
    and WorkshopStampMixin.on_swml_request already treats a missing sid as
    "just don't stamp" rather than an error.

    `app_url` overrides settings.app_url so the caller can pin a canonical
    public origin that differs from whatever host this particular process is
    running under — the multi-domain case these lines exist to survive.
    """
    if app_url:
        settings = _WithAppUrl(settings, app_url)
    return authed_url(settings, f"/agents/workshop/{slug}")


class _WithAppUrl:
    """settings proxy that swaps app_url only, so authed_url() still picks up
    the live SWML basic-auth pair instead of a copy that can go stale."""

    def __init__(self, settings, app_url: str):
        self._settings = settings
        self.app_url = app_url

    def __getattr__(self, name):
        return getattr(self._settings, name)


def ensure_workshop_line(creds: dict, slug: str, settings,
                         app_url: str | None = None,
                         repoint: bool = False) -> dict:
    """Find-or-create the dedicated inbound line handler for `slug`.

    Unlike every other ensure_* in this module this does NOT update the target
    URL when it drifts. These four resources back real phone numbers that are
    printed on the workshop cards and dialed from the PSTN; the app runs behind
    several domains, so "the URL differs from what I would write today" is the
    normal case, not a signal to rewrite. Repointing is an explicit,
    operator-initiated act (`repoint=True`).

    Returns the usual handler dict plus `created` (did this call make it) and
    `current_url` (what it points at NOW, which with repoint=False may differ
    from the URL derived from this process's settings).
    """
    client = client_for(creds)
    name = workshop_line_name(slug)
    target_url = workshop_line_url(settings, slug, app_url)

    resource_id, current_url = _find_webhook(client, name)
    if resource_id and not repoint:
        return {"resource_id": resource_id, "name": name, "created": False,
                "current_url": current_url, "repointed": False}

    # prefer_video=False for every slug including `complete`: a dedicated line
    # is dialed from the PSTN, which has no video leg to prefer. The browser
    # call keeps its own video-preferring handler.
    ensured = _ensure_handler_with_client(client, name, target_url, False)
    ensured.update({"name": name, "created": resource_id is None,
                    "current_url": target_url,
                    "repointed": bool(resource_id and current_url != target_url)})
    return ensured


def _iter_owned_numbers(client):
    """Every phone number on the space, across ALL pages, as raw records.

    list_numbers() above reduces each record to e164+id and reads one page;
    discovery needs `calling_handler_resource_id`, which is what ties a number
    to the workshop line it answers on.
    """
    params: dict = {"page_size": 100}
    for _ in range(_MAX_LISTING_PAGES):
        page = client.phone_numbers.list(**params)
        yield from page.get("data") or []
        next_url = (page.get("links") or {}).get("next")
        if not next_url:
            return
        query = parse_qs(urlsplit(next_url).query)
        params = {k: v[0] for k, v in query.items()
                  if k in ("page_number", "page_size", "page_token")}
        if not params:
            return
    log.warning("stopped walking phone_numbers after %d pages", _MAX_LISTING_PAGES)


def discover_workshop_lines(creds: dict, slugs) -> dict:
    """{slug: e164} read back from the SPACE itself, for every workshop line
    that is actually routed there right now.

    The space is the only description of these four numbers that cannot drift
    per environment. WORKSHOP_STEP_NUMBERS is one hand-typed JSON string (a
    missing quote in it silently empties the whole map), and the workshop_lines
    table lives in whichever database the process booted against — which on
    this app is NOT shared between the Replit workspace and the deployment, so
    rows provisioned from an editor are invisible to production. Both fail
    the same way: every card loses its number AND its browser-call button,
    with the space itself perfectly configured the whole time.

    Matching is on the dedicated-line resource name (showcase-workshop-{slug}
    -line), so nothing else on the space can be mistaken for a workshop line —
    the same binding every other function here relies on.

    Raises whatever the REST client raises; callers treat discovery as
    best-effort and fall back to serving no numbers.
    """
    client = client_for(creds)
    wanted = {workshop_line_name(slug): slug for slug in slugs}
    by_resource = {}
    for h in _iter_webhooks(client):
        slug = wanted.get(h.get("display_name")) or wanted.get(h.get("name"))
        if slug:
            by_resource[h["id"]] = slug
    if not by_resource:
        return {}
    found = {}
    for n in _iter_owned_numbers(client):
        slug = by_resource.get(n.get("calling_handler_resource_id"))
        if slug and n.get("number"):
            found.setdefault(slug, n["number"])
    return found


def mint_guest_token(creds: dict, address_id) -> str:
    """Mint a 2h guest token on the visitor's own space, using the visitor's
    own credentials (never the app's own SW project).

    `address_id` is one id or an iterable of them. More than one matters for
    any agent that TRANSFERS its caller: a guest token authorises only the
    addresses it names, so a token carrying just the concierge's address lets
    the call start and then refuses to move that leg to a demo. The symptom is
    a transfer that returns cleanly and then goes nowhere — the SWAIG result
    says "connecting you", and nothing connects.

    Order is preserved and duplicates dropped, so passing the primary address
    first keeps it first in the grant.
    """
    if isinstance(address_id, str):
        ids = [address_id]
    else:
        ids = list(dict.fromkeys(a for a in address_id if a))
    if not ids:
        raise ValueError("mint_guest_token needs at least one address id")
    resp = requests.post(
        f"https://{creds['space']}/api/fabric/guests/tokens",
        json={"allowed_addresses": ids,
              "expire_at": int(time.time()) + 3600 * 2},
        auth=(creds["project_id"], creds["token"]),
        timeout=15,
    )
    resp.raise_for_status()
    token = resp.json()["token"]
    _log_connection_host(creds["space"], token)
    return token


def _log_connection_host(space: str, token: str) -> None:
    """Record which host a freshly minted guest token tells the SDK to reach.

    A guest token is a JWE. Its FIRST segment is the unencrypted header, and
    that header carries `ch` -- the connection host. The house space mints
    ch=puc.signalwire.com; a visitor's space may not.

    Signed-in visitors can get "Authentication service failed with status
    401" from the SDK on every showcase app while anonymous visitors on the
    house space are fine. The SDK is constructed as SignalWire({token}) with
    no host anywhere in this repo, so if it does not honour `ch` it reaches
    its own default, and every space whose ch differs fails identically.
    Logging ch tells those two explanations apart from the server side.

    Best-effort by construction: only the public header is read, never the
    payload, and any malformed or opaque token is ignored rather than allowed
    to break a mint that already succeeded.
    """
    try:
        header = token.split(".", 1)[0]
        header += "=" * (-len(header) % 4)
        claims = json.loads(base64.urlsafe_b64decode(header))
    except Exception:  # noqa: BLE001 -- diagnostics must never break a mint
        return
    ch = claims.get("ch")
    if ch:
        log.info("guest token minted on %s points the SDK at ch=%s", space, ch)


def list_numbers(creds: dict) -> list[dict]:
    client = client_for(creds)
    result = client.phone_numbers.list()
    return [{"e164": n["number"], "id": n["id"]} for n in result.get("data", [])]


def remove_handler(creds: dict, key: str) -> bool:
    """Delete the showcase-{key} SWML webhook from the visitor's space.

    Idempotent: if no such resource exists, this returns False rather than
    raising, so a repeat click (or a stale page) never surfaces an error.
    """
    client = client_for(creds)
    name = handler_name(key)
    resource_id, _ = _find_webhook(client, name)
    if resource_id is None:
        return False
    client.fabric.swml_webhooks.delete(resource_id)
    return True


def assign_number_to_resource(client, resource_id: str, e164: str) -> dict:
    """Route `e164` to an already-ensured SWML webhook `resource_id`.
    Idempotent: SignalWireRestError 409/422 means the number is already
    routed there, which is treated as success (port of the workshop's
    assign_number_to_agent). Shared by assign_number (registry handlers)
    and the workshop number wizard (routes/workshop_setup.py), which each
    resolve their own resource_id via a different `_ensure_handler_with_client`
    name/target_url before delegating here.
    """
    from signalwire.rest._base import SignalWireRestError

    found = client.phone_numbers.list(filter_number=e164)
    nums = found.get("data", [])
    if not nums:
        raise NumberNotFoundError(f"phone number {e164} not found on this space")
    phone_route_id = nums[0]["id"]

    try:
        client.fabric.resources.assign_phone_route(
            resource_id, phone_route_id=phone_route_id, handler="calling")
    except SignalWireRestError as e:
        if e.status_code not in (409, 422):
            raise
    return {"resource_id": resource_id, "phone_route_id": phone_route_id}


def assign_number(creds: dict, key: str, e164: str, settings) -> dict:
    """Route `e164` to the showcase-{key} handler, provisioning it first if
    needed.
    """
    entry = registry.get(key)
    prefer_video = bool(entry and entry.get("video"))
    client = client_for(creds)
    name = handler_name(key)
    target_url = authed_url(settings, f"/agents/{key}")
    ensured = _ensure_handler_with_client(client, name, target_url, prefer_video)
    return assign_number_to_resource(client, ensured["resource_id"], e164)


def search_available(creds: dict, area_code: str | None, limit: int = 8) -> list[dict]:
    """Available (not-yet-owned) local numbers on the visitor's space,
    optionally scoped to `area_code`. Port of the workshop's
    python/provisioning.py::search_available.
    """
    client = client_for(creds)
    params = {"number_type": "local", "max_results": limit}
    if area_code:
        params["areacode"] = area_code
    found = client.phone_numbers.search(**params)
    # Available-number search returns the number under "e164" (owned-number
    # list uses "number"); fall back so both shapes work. Search results
    # carry no "city" field on some responses -- only "region" -- so
    # locality can stay blank.
    return [{"phone_number": n.get("e164") or n.get("number"),
              "friendly_name": "", "locality": n.get("city") or "",
              "region": n.get("region") or ""} for n in found.get("data", [])]


def purchase_number(creds: dict, e164: str) -> dict:
    """Buy `e164` on the visitor's own space with the visitor's own creds."""
    client = client_for(creds)
    bought = client.phone_numbers.create(number=e164)
    return {"id": bought.get("id"), "e164": bought.get("number", e164),
            "friendly_name": bought.get("name") or ""}
