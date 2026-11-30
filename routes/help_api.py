"""Workshop help chat: the server is the AI Chat API gateway for /staging.

The browser sends a message and a step; the conversation id, config_url and
credentials are all derived here from the server-side session and settings,
the same gateway role routes/chat_api.py plays for the showcase agents.
"""
import hashlib
import logging
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import sessions as sessions_mod
from experiences.workshop_staging.help_agent import BY_STEP, step_note
from ratelimit import client_ip, limiters
from routes.chat_api import CHAT_IDLE_TIMEOUT_S
from swx.ai_chat import (AIChatSession, ChatBusyError, ChatError,
                         ConversationNotFound)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/help")

MAX_MESSAGE_CHARS = 1000
GENERIC_502 = {"error": "The chat service had a problem. Try again."}

_NEXT_LINE = re.compile(r"^\s*Next:\s*(.+?)\s*$", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_SUGGESTIONS = 3
MAX_SUGGESTION_CHARS = 80


def split_suggestions(text: str) -> tuple[str, list[str]]:
    """Split a trailing "Next: a | b | c" line off an agent reply.
    Returns (reply without that line, suggestions). No such line: (text, [])."""
    lines = text.rstrip().split("\n")
    m = _NEXT_LINE.match(lines[-1]) if lines else None
    if not m:
        return text, []
    out = []
    for part in m.group(1).split("|"):
        q = _CONTROL.sub("", part).strip()[:MAX_SUGGESTION_CHARS].strip()
        if q:
            out.append(q)
    return "\n".join(lines[:-1]).rstrip(), out[:MAX_SUGGESTIONS]


def fallback_suggestions(step: str | None, asked: str) -> list[str]:
    """The version's starter prompts, minus the one just sent."""
    prompts = (BY_STEP.get(step or "") or {}).get("prompts") or []
    return [p for p in prompts if p.strip().lower() != asked.strip().lower()][:MAX_SUGGESTIONS]


class ChatBody(BaseModel):
    message: str
    step: str | None = None


# The conversation's config is fixed when it is created, but the attendee keeps
# changing versions. So every turn carries the current step as a server-written
# prefix, which /history strips again.
PAGE_NOTE = "[Page context: "


def _with_page_note(message: str, step: str | None) -> str:
    note = step_note(step)
    return f"{PAGE_NOTE}{note}]\n{message}" if note else message


def _strip_page_note(content: str) -> str:
    if content.startswith(PAGE_NOTE) and "]\n" in content:
        return content.split("]\n", 1)[1]
    return content


def _public_id(sid: str) -> str:
    # The sw_session cookie is a bearer value, so it never leaves this process:
    # the conversation id, config_url and stored rows use this one-way id.
    return hashlib.sha256(sid.encode()).hexdigest()[:24]


def _conv_id(sid: str) -> str:
    # Derived from the session, never accepted from the client.
    return f"help-{_public_id(sid)}"


def _unavailable(request: Request, *, need_app_url: bool):
    """(settings, house creds, None), or (None, None, 503 response)."""
    settings = request.app.state.settings
    if not settings.chat_enabled:
        return None, None, JSONResponse({"error": "chat is turned off"}, 503)
    house = settings.house_creds
    if not house or (need_app_url and not settings.app_url):
        return None, None, JSONResponse({"error": "chat not configured"}, 503)
    return settings, house, None


def _limited(request: Request):
    """429 response when over quota, else None. Does not record a hit."""
    lim = limiters(request)
    if lim["chat_ip"].check(client_ip(request)) and lim["chat_global"].check("*"):
        return None
    window_s = request.app.state.settings.token_rate_window_minutes * 60
    return JSONResponse({"error": "rate limited", "retry_after": window_s}, 429,
                        {"Retry-After": str(window_s)})


def _record_hit(request: Request):
    """Only counted after upstream success: a failed turn must not burn quota."""
    lim = limiters(request)
    lim["chat_ip"].hit(client_ip(request))
    lim["chat_global"].hit("*")


@router.post("/chat")
def chat(body: ChatBody, request: Request):
    settings, house, unavailable = _unavailable(request, need_app_url=True)
    if unavailable:
        return unavailable
    message = body.message.strip()
    if not message:
        return JSONResponse({"error": "empty message"}, 422)
    if len(message) > MAX_MESSAGE_CHARS:
        return JSONResponse(
            {"error": f"message too long (max {MAX_MESSAGE_CHARS} characters)"}, 413)
    if body.step is not None and body.step not in BY_STEP:
        return JSONResponse({"error": "unknown step"}, 422)
    if (limited := _limited(request)):
        return limited

    from swx.provision import authed_url
    path = "/agents/workshop/help?channel=chat"
    if body.step:
        path += f"&step={body.step}"
    sid, _ = sessions_mod.current_session(request)
    path += f"&hs={_public_id(sid)}"
    config_url = authed_url(settings, path)
    conv_id = _conv_id(sid)
    chat_api = AIChatSession(house)

    def send():
        # send() with a config_url creates the conversation if it is missing.
        return chat_api.send(conv_id, _with_page_note(message, body.step),
                             config_url=config_url, timeout_s=CHAT_IDLE_TIMEOUT_S)

    try:
        try:
            turn = send()
        except ConversationNotFound:
            turn = send()  # reaped between turns: config_url recreates it
    except ChatBusyError:
        return JSONResponse({"error": "busy"}, 409)
    except ChatError as exc:
        log.warning("help chat upstream error: %s", exc)  # name/code only, never upstream text
        return JSONResponse(GENERIC_502, 502)
    _record_hit(request)
    handoff = any(isinstance(e, dict) and e.get("type") == "handoff_saved"
                  for e in turn.user_events)
    reply, suggestions = split_suggestions(turn.text)
    if not suggestions:
        suggestions = fallback_suggestions(body.step, message)
    return {"reply": reply, "suggestions": suggestions, "events": turn.user_events,
            "handoff_saved": handoff}


@router.get("/history")
def history(request: Request):
    settings, house, unavailable = _unavailable(request, need_app_url=False)
    if unavailable:
        return []
    if (limited := _limited(request)):
        return limited
    sid, _ = sessions_mod.current_session(request)
    try:
        messages = AIChatSession(house).log(_conv_id(sid))
    except ConversationNotFound:
        return []
    except ChatError as exc:
        log.warning("help history upstream error: %s", exc)
        return JSONResponse(GENERIC_502, 502)
    out = []
    for m in messages:
        content = _strip_page_note(m.content) if m.role == "user" else m.content
        if m.role == "assistant":
            content = split_suggestions(content)[0]
        if content.strip():
            out.append({"role": m.role, "content": content, "timestamp": m.timestamp_s})
    return out


@router.post("/reset")
def reset(request: Request):
    settings, house, unavailable = _unavailable(request, need_app_url=False)
    if unavailable:
        return {"ok": True}
    if (limited := _limited(request)):
        return limited
    sid, _ = sessions_mod.current_session(request)
    try:
        AIChatSession(house).end(_conv_id(sid))
    except ConversationNotFound:
        pass
    except ChatError as exc:
        log.warning("help reset upstream error: %s", exc)
        return JSONResponse(GENERIC_502, 502)
    return {"ok": True}
