"""Text chat with showcase agents over the SignalWire AI Chat API.

The browser holds nothing but its sw_session cookie. Conversation ids are
derived server-side from the session, config_url is injected per agent
key, and house credentials never leave this process: this router plays
the "gateway" role from the Chat API docs, with the app's own session
auth instead of a publishable key.
"""
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import sessions as sessions_mod
from ratelimit import client_ip, limiters
from swx.ai_chat import (AIChatSession, ChatBusyError, ChatError,
                         ConversationNotFound)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chat")

# A quarter of the API's 3600s default: long enough to read a demo page
# mid-conversation, short enough that an abandoned tab stops holding a
# conversation open.
CHAT_IDLE_TIMEOUT_S = 900

MAX_MESSAGE_BYTES = 2048  # same cap as /api/events


class ChatMessage(BaseModel):
    message: str


class StartBody(BaseModel):
    handoff: str | None = None


class EndBody(BaseModel):
    capture: bool = False


def _conv_id(sid: str, key: str) -> str:
    # Derived from the session, never accepted from the client: a browser
    # can only reach its own session's conversation, one per agent key.
    return f"chat-{key}-{sid[:16]}"


def _store(request: Request):
    # Spec 4.2 ("roots older than the chat idle timeout are evicted on
    # access"): every chat endpoint reaches the store through here, so one
    # call bounds the whole chat side. Without it a visitor's order number
    # and delivery address sit in process memory until restart.
    store = request.app.state.order_desk_store
    store.evict_idle(CHAT_IDLE_TIMEOUT_S)
    return store


def _context(request: Request, key: str):
    """Availability 503s first (so an unusable state never burns quota),
    then the 404 gate, then the session. Mirrors /api/token/{experience}."""
    settings = request.app.state.settings
    if not settings.chat_enabled:
        raise HTTPException(status_code=503, detail="Chat is turned off on this deployment.")
    house = settings.house_creds
    if not house:
        raise HTTPException(status_code=503,
                            detail="Chat runs on this app's own SignalWire "
                                   "Space, which isn't configured on this "
                                   "deployment.")
    if not settings.app_url:
        raise HTTPException(status_code=503,
                            detail="Chat needs a public APP_URL so "
                                   "SignalWire can fetch the agent "
                                   "configuration.")
    from experiences import registry as expreg
    from experiences.demo_toggles import is_off
    entry = expreg.get(key)
    if not entry or entry.get("hidden") or not entry.get("chat") or is_off(key):
        raise HTTPException(status_code=404, detail="No chat for this experience")
    from swx.provision import authed_url
    config_url = authed_url(settings, f"/agents/{key}")
    sid, rec = sessions_mod.current_session(request)
    root = _conv_id(sid, key)
    # The root rides the config_url on EVERY conversation this router
    # creates, handoff or not. It is the one carrier of the thread id the
    # chat transport controls end to end: the agent reads it in
    # on_swml_request and seeds it into global_data, so a SWAIG POST resolves
    # its thread from global_data rather than from a `conversation_id` field
    # the Chat API is not confirmed to send. Root is session-derived here,
    # never taken from the browser.
    sep = "&" if "?" in config_url else "?"
    config_url = f"{config_url}{sep}handoff={root}"
    return rec, root, AIChatSession(house), config_url


def _check_limits(request: Request, rec: dict):
    """429 response when over quota, else None. Does not record a hit."""
    settings = request.app.state.settings
    window = timedelta(minutes=settings.token_rate_window_minutes)
    now = datetime.now(timezone.utc)
    rec.setdefault("chat_turns", [])
    rec["chat_turns"] = [t for t in rec["chat_turns"] if now - t < window]
    if len(rec["chat_turns"]) >= settings.chat_rate_limit:
        # CHAT_RATE_LIMIT=0 is how an operator turns per-session chat off,
        # and it leaves this list empty: min() on it would raise and the
        # visitor would get a 500 instead of the 429 the setting means.
        # Fall back to the whole window in that case.
        if rec["chat_turns"]:
            oldest = min(rec["chat_turns"])
            retry = max(1, int((oldest + window - now).total_seconds() // 60))
        else:
            retry = max(1, settings.token_rate_window_minutes)
        return JSONResponse(status_code=429, content={
            "detail": "Chat limit reached for now. "
                      f"Try again in about {retry} minutes.",
            "retry_after_minutes": retry})
    lim = limiters(request)
    if not (lim["chat_ip"].check(client_ip(request))
            and lim["chat_global"].check("*")):
        return JSONResponse(status_code=429, content={
            "detail": "Chat limit reached for now. Try again later.",
            "retry_after_minutes": settings.token_rate_window_minutes})
    return None


def _record_hit(request: Request, rec: dict):
    """Only counted after upstream success: a failed turn must not burn
    the visitor's quota (same rule as token minting)."""
    rec["chat_turns"].append(datetime.now(timezone.utc))
    lim = limiters(request)
    lim["chat_ip"].hit(client_ip(request))
    lim["chat_global"].hit("*")


def _upstream_error(exc: ChatError):
    # Codes stay server-side; the visitor gets a sentence, the log gets
    # the name. The detail they need lives in the agent's own logs.
    log.warning("chat upstream error: %s", exc)
    return JSONResponse(status_code=502, content={
        "detail": "The chat service had a problem with that turn. Try again."})


@router.get("/{key}/root")
def chat_root(key: str, request: Request):
    _, root, _, _ = _context(request, key)
    return {"root": root}


@router.post("/{key}/start")
def start_chat(key: str, request: Request, body: StartBody | None = None):
    rec, root, chat, config_url = _context(request, key)
    body = body or StartBody()
    store = _store(request)
    # Check quota before allocating anything: a refused request (429) must
    # not leave a phantom leg id allocated with current_chat_id() pointing
    # at a conversation that was never created.
    limited = _check_limits(request, rec)
    if limited:
        return limited
    if body.handoff:
        if body.handoff != root:
            raise HTTPException(status_code=404, detail="No such conversation")
        # Only the leg allocation is handoff-specific now; config_url
        # already carries the root (see _context).
        conv_id = store.next_chat_id(root)
    else:
        conv_id = store.current_chat_id(root)
    try:
        created = chat.create(conv_id, config_url,
                              timeout_s=CHAT_IDLE_TIMEOUT_S, reinit=True)
    except ChatError as exc:
        return _upstream_error(exc)
    _record_hit(request, rec)  # the greeting is a billed model turn
    return {"greeting": created.initial_message or "",
            "timeout_s": CHAT_IDLE_TIMEOUT_S,
            "root": root, "conv_id": conv_id}


@router.post("/{key}/message")
def send_message(key: str, body: ChatMessage, request: Request):
    if len(body.message.encode("utf-8")) > MAX_MESSAGE_BYTES:
        raise HTTPException(status_code=413, detail="Message too long")
    if not body.message.strip():
        raise HTTPException(status_code=422, detail="Empty message")
    rec, root, chat, config_url = _context(request, key)
    conv_id = _store(request).current_chat_id(root)
    limited = _check_limits(request, rec)
    if limited:
        return limited
    resumed_fresh = False
    try:
        try:
            turn = chat.send(conv_id, body.message)
        except ConversationNotFound:
            # Idle-reaped. The one-turn shortcut (chat with config_url)
            # delivers NO user_event on the creating turn, so the visitor's
            # first message after an expiry would lose its cards, grid
            # filters, and demo-page events. Recreate explicitly, then
            # send: one extra billed call per expiry buys back the whole
            # event lane.
            chat.create(conv_id, config_url,
                       timeout_s=CHAT_IDLE_TIMEOUT_S, reinit=True)
            turn = chat.send(conv_id, body.message)
            resumed_fresh = True
    except ChatBusyError:
        # One turn at a time per conversation is the contract, not a
        # transient failure. The panel disables its composer, so reaching
        # this means a second tab; the right response is "wait".
        return JSONResponse(status_code=409, content={"busy": True})
    except ChatError as exc:
        return _upstream_error(exc)
    _record_hit(request, rec)
    out = {"reply": turn.text, "events": turn.user_events}
    if resumed_fresh:
        out["resumed_fresh"] = True
    return out


@router.get("/{key}/log")
def chat_log(key: str, request: Request):
    rec, root, chat, _ = _context(request, key)
    conv_id = _store(request).current_chat_id(root)
    try:
        messages = chat.log(conv_id)
    except ConversationNotFound:
        return {"messages": [], "timeout_s": CHAT_IDLE_TIMEOUT_S,
                "last_activity_s": None, "active": False}
    except ChatError as exc:
        return _upstream_error(exc)
    stamps = [m.timestamp_s for m in messages if m.timestamp_s]
    return {"messages": [{"role": m.role, "content": m.content,
                          "timestamp_s": m.timestamp_s} for m in messages],
            "timeout_s": CHAT_IDLE_TIMEOUT_S,
            "last_activity_s": max(stamps) if stamps else None,
            "active": True}


def _chat_summary(messages) -> str | None:
    tail = [m for m in messages if (m.content or "").strip()][-6:]
    if not tail:
        return None
    label = {"user": "Customer", "assistant": "Agent"}
    return " ".join(f"{label.get(m.role, m.role.title())}: {m.content.strip()}" for m in tail)


@router.post("/{key}/end")
def end_chat(key: str, request: Request, body: EndBody | None = None):
    rec, root, chat, _ = _context(request, key)
    # A JSON body (even `{}`) means the caller speaks the handoff-aware
    # contract and wants `root` back; the panel's sendBeacon posts no body
    # at all, so that legacy shape (`{"status": "ended"}` only) stays exact
    # for it -- see tests/test_chat_api.py::test_end_is_idempotent.
    include_root = body is not None
    body = body or EndBody()
    store = _store(request)
    conv_id = store.current_chat_id(root)
    summary = None
    if body.capture:
        try:
            summary = _chat_summary(chat.log(conv_id))
        except ChatError:
            summary = None
        # Capture before ending upstream: an end() failure (other than
        # ConversationNotFound) must not drop the summary the visitor is
        # about to hand off with.
        store.capture(conv_id, "chat", summary)
    try:
        chat.end(conv_id)
    except ConversationNotFound:
        pass  # already gone; ending twice is not an error
    except ChatError as exc:
        return _upstream_error(exc)
    result = {"status": "ended"}
    if include_root:
        result["root"] = root
    return result
