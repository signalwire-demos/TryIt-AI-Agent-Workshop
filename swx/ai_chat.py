"""Direct-path client for the SignalWire AI Chat API (JSON-RPC 2.0).

Implements the documented wire protocol over httpx because the SDK's
ai_chat module (AIChatClient/ChatGateway) exists only in unreleased dev
wheels. When it ships stable, swap these internals for AIChatClient; the
public surface here is what routes/chat_api.py depends on.

Every "things that will bite you" item from the API doc is handled HERE
and nowhere else: errors arrive under HTTP 200 (check the `error` key);
bodies may lead with keepalive whitespace (read fully, then parse);
chat_log timestamps are epoch MICROseconds (converted to seconds at this
boundary, with a magnitude assertion); chat_log contains system entries
(filtered so a prompt can never leak past this file). Identity rides in
HTTP Basic auth only; the token never appears in logs or exceptions.
"""
import json
import uuid
from dataclasses import dataclass

import httpx

ERROR_NAMES = {
    -32001: "CONVERSATION_NOT_FOUND", -32002: "CONFIG_FETCH_ERROR",
    -32003: "OPENAI_API_ERROR", -32004: "DATABASE_ERROR",
    -32005: "RATE_LIMIT_EXCEEDED", -32006: "CHAT_RATE_LIMITED",
    -32007: "CHAT_IN_PROGRESS", -32008: "CONFIG_VALIDATION_ERROR",
    -32009: "AUTH_REQUIRED", -32600: "INVALID_REQUEST",
    -32601: "METHOD_NOT_FOUND", -32602: "INVALID_PARAMS",
    -32603: "INTERNAL_ERROR", -32700: "PARSE_ERROR",
}


class ChatError(Exception):
    """A JSON-RPC failure from the Chat API. Upstream messages are coarse
    by design; the code/name pair is the useful part."""
    def __init__(self, code: int, message: str = ""):
        self.code = code
        self.name = ERROR_NAMES.get(code, "UNKNOWN")
        super().__init__(f"{self.name} ({code})")


class ChatBusyError(ChatError):
    """-32007: a turn is already running. Wait, don't retry."""


class ConversationNotFound(ChatError):
    """-32001: idle-reaped or never created."""


def _error_for(code: int, message: str) -> ChatError:
    cls = {-32007: ChatBusyError, -32001: ConversationNotFound}.get(code, ChatError)
    return cls(code, message)


@dataclass
class CreateResult:
    status: str
    initial_message: str | None


@dataclass
class TurnResult:
    text: str
    user_events: list


@dataclass
class Message:
    role: str
    content: str
    timestamp_s: float | None


def _norm_events(ev) -> list:
    if ev is None:
        return []
    items = ev if isinstance(ev, list) else [ev]
    # The API wraps each item under an {"event": {...}} envelope; consoles
    # expect the bare tool_activity dict, the same shape the voice path
    # already feeds them, so strip the wrapper here.
    return [item.get("event") if isinstance(item, dict)
            and isinstance(item.get("event"), dict) else item
            for item in items]


def _us_to_s(ts) -> float | None:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return None
    # chat_log timestamps are epoch MICROseconds. A value small enough to be
    # seconds (or even milliseconds) means the API changed units under us;
    # the 1000x mistake is silent everywhere else, so fail loud here.
    if ts <= 1e14:
        raise ChatError(-32603, f"expected epoch microseconds, got {ts}")
    return ts / 1_000_000.0


class AIChatSession:
    def __init__(self, creds: dict, timeout: float = 90.0, transport=None):
        self._url = f"https://{creds['space']}/api/ai/chat"
        self._auth = (creds["project_id"], creds["token"])
        self._client_kw = {"timeout": timeout}
        if transport is not None:
            self._client_kw["transport"] = transport

    def _rpc(self, method: str, params: dict) -> dict:
        payload = {"jsonrpc": "2.0", "method": method, "params": params,
                   "id": uuid.uuid4().hex}
        try:
            with httpx.Client(**self._client_kw) as client:
                resp = client.post(self._url, json=payload, auth=self._auth)
        except httpx.HTTPError as exc:
            # Callers handle ChatError only; a network failure must not
            # surface as a raw httpx exception (and must not echo the URL's
            # credentials). str(exc) here contains no auth material because
            # auth rides in a header, but keep the message generic anyway.
            raise ChatError(-32603, "transport failure") from exc
        # Slow turns stream keepalive whitespace before the JSON so proxies
        # don't sever the connection. resp.text is the complete body and
        # json.loads tolerates leading whitespace; never sniff first bytes.
        try:
            body = json.loads(resp.text)
        except ValueError as exc:
            raise ChatError(-32700, "unparseable response") from exc
        # JSON-RPC puts failures in the body under HTTP 200: the error key
        # decides, not the status code.
        if isinstance(body.get("error"), dict):
            err = body["error"]
            raise _error_for(int(err.get("code", -32603)),
                             str(err.get("message", "")))
        if resp.status_code != 200:
            raise ChatError(-32603, f"HTTP {resp.status_code}")
        result = body.get("result")
        return result if isinstance(result, dict) else {}

    def create(self, conv_id: str, config_url: str, *, timeout_s: int,
               reinit: bool = False) -> CreateResult:
        result = self._rpc("create_conversation", {
            "id": conv_id, "config_url": config_url,
            "conversation_timeout": timeout_s, "reinit": reinit})
        return CreateResult(status=str(result.get("status", "")),
                            initial_message=result.get("initial_message"))

    def send(self, conv_id: str, message: str, *,
             config_url: str | None = None,
             timeout_s: int | None = None) -> TurnResult:
        params = {"id": conv_id, "message": message}
        if config_url is not None:
            # chat-with-config_url creates the conversation if missing:
            # one billed turn instead of create+chat's two. No greeting.
            params["config_url"] = config_url
        if timeout_s is not None:
            params["conversation_timeout"] = timeout_s
        result = self._rpc("chat", params)
        return TurnResult(text=str(result.get("response", "")),
                          user_events=_norm_events(result.get("user_event")))

    def log(self, conv_id: str) -> list[Message]:
        result = self._rpc("chat_log", {"id": conv_id})
        out = []
        for m in result.get("chat_log") or []:
            if m.get("role") not in ("user", "assistant"):
                continue  # system/system-log entries are our own prompt
            content = m.get("content")
            # Tool-turn entries arrive with content None (and occasionally
            # whitespace); stringifying them painted literal "None" bubbles
            # into every replayed transcript. An entry with nothing to say
            # is not a message.
            if not isinstance(content, str) or not content.strip():
                continue
            out.append(Message(role=m["role"], content=content,
                               timestamp_s=_us_to_s(m.get("timestamp"))))
        return out

    def end(self, conv_id: str) -> None:
        self._rpc("end_conversation", {"id": conv_id})
