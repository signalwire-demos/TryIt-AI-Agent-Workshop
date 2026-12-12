"""Anonymous browser sessions. Credentials live here in memory ONLY."""
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

# The __Host- prefix makes browsers refuse this cookie unless it is Secure,
# Path=/ and carries no Domain. So a sibling *.signalwire.io site (every other
# demo shares the parent domain) cannot plant a session id here and wait for a
# visitor to connect their Space into it.
COOKIE = "__Host-sw_session"

log = logging.getLogger(__name__)


def _now():
    return datetime.now(timezone.utc)


def new_session_id() -> str:
    return secrets.token_urlsafe(32)


class SessionStore:
    def __init__(self, ttl_hours: float | None = None):
        if ttl_hours is None:
            ttl_hours = float(os.getenv("SESSION_TTL_HOURS", "12"))
        if ttl_hours <= 0:
            ttl_hours = 12.0  # a zero/negative TTL would wipe every session per request
        self.ttl = timedelta(hours=ttl_hours)
        self._data: dict[str, dict] = {}

    def ensure(self, sid: str) -> dict:
        rec = self._data.get(sid)
        if rec is None:
            rec = {"created_at": _now(), "last_seen": _now(),
                   "sw_creds": None, "token_mints": [],
                   "setup": {}, "claimed": []}
            self._data[sid] = rec
        rec["last_seen"] = _now()
        return rec

    def get(self, sid: str) -> dict | None:
        return self._data.get(sid)

    def sweep(self):
        cutoff = _now() - self.ttl
        stale = [s for s, r in self._data.items() if r["last_seen"] < cutoff]
        for sid in stale:
            del self._data[sid]


STORE = SessionStore()


_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def foreign_origin(request: Request) -> bool:
    """True when a browser says this request came from another origin.

    SameSite=Lax does not stop a sibling *.signalwire.io page: browsers count
    every subdomain of the parent as the same site, so its requests carry the
    visitor's cookie. The Origin header is what tells them apart. A request
    with no Origin is not a cross-origin browser request (browsers send one on
    every cross-origin write), so server-to-server callers are unaffected.
    "null" (sandboxed frames, file: pages) is foreign.
    """
    origin = request.headers.get("origin")
    if origin is None:
        return False
    from urllib.parse import urlsplit
    netloc = urlsplit(origin).netloc.lower()
    own = {(request.headers.get("host") or "").lower()}
    # The canonical APP_URL counts as ours too: during a domain move the page
    # can be served on one name while the app is configured under the other.
    app_url = getattr(getattr(request.app.state, "settings", None), "app_url", "") or ""
    if app_url:
        own.add(urlsplit(app_url).netloc.lower())
    return netloc not in own


def attach(app):
    @app.middleware("http")
    async def _session_cookie(request: Request, call_next):
        # Every /api/ write acts on the caller's session, and a connected
        # session acts with the visitor's own SignalWire credentials. Refuse
        # writes another origin's page sends with that cookie attached.
        if (request.method in _WRITE_METHODS and request.url.path.startswith("/api/")
                and foreign_origin(request)):
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=403,
                                content={"detail": "cross-origin request refused"})
        sid = request.cookies.get(COOKIE)
        is_new = not sid or STORE.get(sid) is None
        if is_new:
            sid = new_session_id()
        request.state.session_id = sid
        STORE.ensure(sid)
        STORE.sweep()
        response = await call_next(request)
        if is_new:
            response.set_cookie(COOKIE, sid, max_age=12 * 60 * 60,
                                httponly=True, samesite="lax",
                                secure=True, path="/")
        return response


def current_session(request: Request) -> tuple[str, dict]:
    sid = request.state.session_id
    return sid, STORE.ensure(sid)


def require_connected_space(request: Request) -> dict:
    rec = STORE.get(getattr(request.state, "session_id", ""))
    creds = (rec or {}).get("sw_creds")
    if not creds:
        raise HTTPException(status_code=403, detail={"needs_connected": True})
    return creds


def require_pathfinder_creds(request: Request) -> dict:
    """Creds for a Pathfinder run: the visitor's connected space when present,
    else the app's house space. Pathfinder is the one outbound path allowed on
    house creds because its dial is on-net only (Call Fabric address to Call
    Fabric address on one space, no PSTN leg, no number), so it cannot be used
    to call anyone. The returned dict carries `_house: True` on the fallback so
    the route can apply the per-session quota and per-tree handlers."""
    rec = STORE.get(getattr(request.state, "session_id", ""))
    creds = (rec or {}).get("sw_creds")
    if creds:
        return creds
    house = request.app.state.settings.house_creds
    if house:
        return {**house, "_house": True}
    # Same operator misconfiguration require_inbound_creds names below. A
    # bare {"needs_connected": True} carries no sentence, so anything but the
    # Pathfinder page's own mapping (logs, curl, a future UI) would see no
    # reason at all. tests/test_every_demo_starts_anonymously.py pins it.
    log.error(
        "Anonymous Pathfinder runs are unavailable: no house space configured. "
        "Set SIGNALWIRE_SPACE_NAME (or SIGNALWIRE_SPACE), SIGNALWIRE_PROJECT_ID "
        "and SIGNALWIRE_TOKEN so visitors can start a run without connecting a space.")
    raise HTTPException(status_code=403, detail={
        "needs_connected": True,
        "error": "Pathfinder runs aren't available right now — this app has no "
                 "host SignalWire Space configured. Connect your own Space to "
                 "start a run with your credentials."})


def require_inbound_creds(request: Request) -> dict:
    """Creds for INBOUND calling (visitor dials an agent): the visitor's own
    connected space when present, else the app's house space. Inbound is
    never login-gated; 403 only when no house creds are configured either.
    Outbound endpoints must keep using require_connected_space (Pathfinder's
    on-net-only run is the one exception: require_pathfinder_creds)."""
    rec = STORE.get(getattr(request.state, "session_id", ""))
    creds = (rec or {}).get("sw_creds")
    if creds:
        return creds
    house = request.app.state.settings.house_creds
    if house:
        return house
    # Reaching here is an OPERATOR misconfiguration, not a visitor one: the
    # app has no house space, so click-to-call is dead for every anonymous
    # visitor on every demo. The browser would otherwise show only the bare
    # string "no token" (templates/workshop.html), which says nothing about
    # the cause, so name it. The frontend already renders a returned
    # `error` field in preference to that placeholder.
    log.error(
        "Anonymous inbound calling is unavailable: no house space configured. "
        "Set SIGNALWIRE_SPACE_NAME (or SIGNALWIRE_SPACE), SIGNALWIRE_PROJECT_ID "
        "and SIGNALWIRE_TOKEN so visitors can call in without connecting a space.")
    raise HTTPException(status_code=403, detail={
        "needs_connected": True,
        "error": "Browser calling isn't available right now — this app has no "
                 "host SignalWire Space configured. Connect your own Space to "
                 "place the call with your credentials."})
