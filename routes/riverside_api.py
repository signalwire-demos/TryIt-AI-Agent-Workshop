"""Healthcare Front Desk (Riverside): the chat gateway, handoff to a call and back, and the
code panel's feeds. Everything is same-origin and runs on the house space.

G = /api/healthcare/chat (the trailing slash is optional):

  POST G                  ChatGateway: start | chat | log | end (Bearer key)
  POST G/escalate         HandoffRouter: end the text leg (origin only)
  POST G/handoff          HandoffRouter: end the call, get the next handle
  POST G/say              HandoffRouter: type into the live call
  GET  /api/healthcare/config   gateway URL and publishable key
  GET  /api/healthcare/code     agent.py source and the line ranges to light up
  GET  /api/healthcare/events   what ran in this conversation, by chat handle

The gateway is built on first use (experiences/riverside/hosting.py), so the
SDK's routers are reached through a dispatcher rather than mounted at boot.
"""
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.routing import Route

from experiences.riverside import agent as ava
from experiences.riverside.hosting import RiversideUnavailable, code_map, hub, root_of
from ratelimit import client_ip, limiters

router = APIRouter(prefix="/api/healthcare")

SUFFIXES = ("/escalate", "/handoff", "/say")
MAX_BODY = 64 * 1024  # the gateway's own request cap; nothing larger is read here


async def _read_body(receive) -> bytes | None:
    """The whole request body, or None when it is over MAX_BODY."""
    body = b""
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return body
        body += message.get("body", b"")
        if len(body) > MAX_BODY:
            return None
        if not message.get("more_body"):
            return body


def _replay(body: bytes, receive):
    """A `receive` that hands the already-read body to the downstream app once."""
    sent = False

    async def replay():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


def _over_limit(request: Request, body: dict) -> bool:
    """Per-IP and process-wide caps on chat turns (the house space pays for each)."""
    if body.get("method", "chat") != "chat":
        return False
    lim, ip = limiters(request), client_ip(request)
    if not (lim["chat_ip"].check(ip) and lim["chat_global"].check("*")):
        return True
    lim["chat_ip"].hit(ip)
    lim["chat_global"].hit("*")
    return False


class GatewayDispatch:
    """Forwards a request to the SDK's routers once the gateway exists.

    The gateway streams its response (keepalive padding on slow turns), so the
    request is forwarded as ASGI rather than buffered into a Response.
    """

    def __init__(self, suffix: str):
        self.suffix = suffix  # the path inside the SDK sub-app

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        settings = request.app.state.settings
        if not settings.chat_enabled:
            return await JSONResponse({"error": "Chat is switched off right now."}, status_code=503)(scope, receive, send)
        try:
            entry = hub.entry()
        except RiversideUnavailable as e:
            return await JSONResponse({"error": str(e)}, status_code=503)(scope, receive, send)
        if self.suffix == "/" and request.method == "POST":
            # Read the (small) body to decide, then replay it downstream.
            raw = await _read_body(receive)
            if raw is None:
                return await JSONResponse({"error": "request too large"}, status_code=413)(scope, receive, send)
            receive = _replay(raw, receive)
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and _over_limit(request, parsed):
                return await JSONResponse({"error": "busy"}, status_code=429)(scope, receive, send)
        inner = dict(scope, path=self.suffix, raw_path=self.suffix.encode(), root_path="")
        await entry.app(inner, receive, send)


def mount_gateways(app) -> None:
    """Register the gateway and handoff paths. The widget posts to the bare
    /api/healthcare/chat, which the SDK router answers at its root."""
    for path, suffix in (("/api/healthcare/chat", "/"), ("/api/healthcare/chat/", "/"),
                         *((f"/api/healthcare/chat{s}", s) for s in SUFFIXES)):
        app.router.routes.append(Route(path, GatewayDispatch(suffix)))


@router.get("/config")
def config(request: Request):
    """What the page needs to start a chat. The key is publishable by design."""
    if not hub.settings:
        return JSONResponse({"error": "The Healthcare Front Desk isn't configured."}, status_code=503)
    base = hub.public_base(str(request.base_url))
    return JSONResponse({"gatewayUrl": f"{base}/api/healthcare/chat", "chatKey": hub.key},
                        headers={"Cache-Control": "no-store"})


@router.get("/code")
def code():
    return code_map()


@router.get("/events")
def events(handle: str = ""):
    try:
        entry = hub.entry()
    except RiversideUnavailable as e:
        return JSONResponse({"error": str(e)}, status_code=503)
    try:
        session = root_of(entry.gateway.read_handle(handle))
    except Exception:
        return JSONResponse({"error": "unknown conversation"}, status_code=404)
    return JSONResponse({"events": list(ava.EVENTS.get(session, [])),
                         "legs": [leg["medium"] for leg in hub.transcripts.get(session, [])]},
                        headers={"Cache-Control": "no-store"})
