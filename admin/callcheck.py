"""Ask SignalWire whether an open call row is actually still up.

`admin.queries.ghost_calls` can only see the database: a row with no ended_at
whose started_at is old. That is a good signal that something went wrong, but
it says nothing about whether a channel is really held. The two failure modes
look identical locally and need opposite responses:

  * the post-prompt never arrived and the row is simply stale -- costs nothing
  * a call really is wedged on the platform -- costs money until it is cleared

Only the platform can tell them apart, so this module asks it. Everything here
is best-effort: the control room is opened mid-event, and a slow or unreachable
API must degrade to "unverified" rather than delay or break the page.
"""
import time

import requests

# LaML statuses that mean a channel is genuinely still up.
_LIVE = {"queued", "initiated", "ringing", "in-progress"}
# ...and the ones that mean the platform already closed it.
_ENDED = {"completed", "busy", "failed", "no-answer", "canceled", "cancelled"}

TIMEOUT_SECONDS = 4.0
CACHE_TTL_SECONDS = 60
# One page load must not become hundreds of API calls when the table is full
# of stale rows. Anything past the cap reports as unverified.
MAX_LOOKUPS = 25

_cache: dict[str, tuple[float, str]] = {}


def reset_cache() -> None:
    _cache.clear()


def _lookup(call_id: str, creds: dict) -> str:
    url = (f"https://{creds['space']}/api/laml/2010-04-01"
           f"/Accounts/{creds['project_id']}/Calls/{call_id}.json")
    try:
        resp = requests.get(url, auth=(creds["project_id"], creds["token"]),
                            timeout=TIMEOUT_SECONDS)
    except Exception:
        # Transport failure, DNS, TLS, timeout: we learned nothing.
        return "unknown"

    if resp.status_code == 404:
        # No LaML record. Either the id was never a platform call, or it is a
        # WebRTC/Fabric leg, which LaML does not list. Callers must not
        # upgrade this into "it never happened".
        return "no-record"
    if resp.status_code != 200:
        return "unknown"

    try:
        status = str(resp.json().get("status") or "").lower()
    except Exception:
        return "unknown"
    if status in _LIVE:
        return "live"
    if status in _ENDED:
        return "ended"
    return "unknown"


def verify(call_ids, creds) -> dict:
    """Map each call_id to 'live', 'ended', 'no-record' or 'unknown'.

    Never raises. Every id passed in appears in the result, so a caller can
    zip it against its rows without worrying about which ones were skipped.
    """
    ids = list(call_ids)
    if not creds:
        return {cid: "unknown" for cid in ids}

    now = time.monotonic()
    out: dict[str, str] = {}
    budget = MAX_LOOKUPS
    for cid in ids:
        if not cid:
            out[cid] = "unknown"
            continue
        cached = _cache.get(cid)
        if cached and now - cached[0] < CACHE_TTL_SECONDS:
            out[cid] = cached[1]
            continue
        if budget <= 0:
            out[cid] = "unknown"
            continue
        budget -= 1
        status = _lookup(cid, creds)
        # A transient failure must not pin the row to "unverified" for the
        # whole TTL; only a real answer is worth remembering.
        if status != "unknown":
            _cache[cid] = (now, status)
        out[cid] = status
    return out
