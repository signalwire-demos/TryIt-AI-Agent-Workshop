"""Unit tests for the AI Chat JSON-RPC client. Upstream is a
httpx.MockTransport; nothing here touches the network."""
import json

import httpx
import pytest

from swx.ai_chat import (AIChatSession, ChatBusyError, ChatError,
                         ConversationNotFound)

CREDS = {"space": "sp.signalwire.com", "project_id": "p-1", "token": "tok-1"}


def _session(handler):
    return AIChatSession(CREDS, transport=httpx.MockTransport(handler))


def _rpc_ok(result):
    return httpx.Response(200, json={"jsonrpc": "2.0", "result": result, "id": "1"})


def test_url_and_basic_auth_identity_never_in_params():
    captured = {}
    def handler(req):
        captured["url"] = str(req.url)
        captured["auth"] = req.headers.get("authorization", "")
        captured["body"] = json.loads(req.content)
        return _rpc_ok({"status": "ended", "id": "c1"})
    _session(handler).end("c1")
    assert captured["url"] == "https://sp.signalwire.com/api/ai/chat"
    assert captured["auth"].startswith("Basic ")
    params = captured["body"]["params"]
    # project_id/token/space_id as body keys are INVALID per the API doc.
    assert "project_id" not in params and "token" not in params
    assert captured["body"]["method"] == "end_conversation"


def test_error_arrives_under_http_200():
    def handler(req):
        return httpx.Response(200, json={
            "jsonrpc": "2.0",
            "error": {"code": -32007, "message": "busy"}, "id": "1"})
    with pytest.raises(ChatBusyError) as exc:
        _session(handler).send("c1", "hi")
    assert exc.value.code == -32007
    assert exc.value.name == "CHAT_IN_PROGRESS"


def test_conversation_not_found_is_typed():
    def handler(req):
        return httpx.Response(200, json={
            "jsonrpc": "2.0",
            "error": {"code": -32001, "message": "no"}, "id": "1"})
    with pytest.raises(ConversationNotFound):
        _session(handler).send("c1", "hi")


def test_whitespace_prefixed_body_parses():
    payload = json.dumps({"jsonrpc": "2.0", "result": {"response": "hello"},
                          "id": "1"}).encode()
    def handler(req):
        return httpx.Response(200, content=b"   \n\n " + payload,
                              headers={"content-type": "application/json"})
    assert _session(handler).send("c1", "hi").text == "hello"


def test_user_event_normalized_to_list():
    def handler(req):
        return _rpc_ok({"response": "ok",
                        "user_event": {"type": "tool_activity", "name": "t"}})
    events = _session(handler).send("c1", "hi").user_events
    assert isinstance(events, list) and events[0]["name"] == "t"

    def handler_none(req):
        return _rpc_ok({"response": "ok"})
    assert _session(handler_none).send("c1", "hi").user_events == []


def test_user_event_envelope_is_unwrapped():
    # The AI Chat API wraps each item under an {"event": {...}} envelope.
    # Consoles expect the bare tool_activity dict (the shape the voice path
    # already feeds them), so the envelope must be stripped here.
    inner = {"type": "tool_activity", "name": "describe_demo",
             "args": {"key": "bobbys"}, "result": "...", "say": [], "step": None}
    def handler(req):
        return _rpc_ok({"response": "ok", "user_event": [{"event": inner}]})
    events = _session(handler).send("c1", "hi").user_events
    assert events == [inner]

    # A bare (unwrapped) dict passes through unchanged.
    def handler_bare(req):
        return _rpc_ok({"response": "ok", "user_event": [inner]})
    events_bare = _session(handler_bare).send("c1", "hi").user_events
    assert events_bare == [inner]


def test_send_passes_config_url_and_timeout_only_when_given():
    bodies = []
    def handler(req):
        bodies.append(json.loads(req.content))
        return _rpc_ok({"response": "ok"})
    s = _session(handler)
    s.send("c1", "hi")
    assert "config_url" not in bodies[0]["params"]
    s.send("c1", "hi", config_url="https://x/agents/y", timeout_s=900)
    assert bodies[1]["params"]["config_url"] == "https://x/agents/y"
    assert bodies[1]["params"]["conversation_timeout"] == 900


def test_create_returns_initial_message_and_sends_reinit():
    bodies = []
    def handler(req):
        bodies.append(json.loads(req.content))
        return _rpc_ok({"status": "created", "id": "c1",
                        "initial_message": "Welcome!"})
    r = _session(handler).create("c1", "https://x/agents/y",
                                 timeout_s=900, reinit=True)
    assert r.initial_message == "Welcome!"
    p = bodies[0]["params"]
    assert p["reinit"] is True and p["conversation_timeout"] == 900


def test_log_filters_system_entries_and_converts_microseconds():
    def handler(req):
        return _rpc_ok({"chat_log": [
            {"role": "system", "content": "MY SECRET PROMPT"},
            {"role": "system-log", "content": "marker"},
            {"role": "user", "content": "hi", "timestamp": 1786387416502774},
            {"role": "assistant", "content": "hello", "timestamp": 1786387421533824},
        ]})
    msgs = _session(handler).log("c1")
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert all("SECRET" not in m.content for m in msgs)
    # epoch microseconds became epoch seconds (~1.79e9, not 1.79e15)
    assert 1.7e9 < msgs[0].timestamp_s < 2.1e9


def test_log_skips_null_and_blank_content_entries():
    # chat_log entries from tool turns arrive with content: None; they must
    # not become "None" bubbles on replay.
    def handler(req):
        return _rpc_ok({"chat_log": [
            {"role": "assistant", "content": None, "timestamp": 1.7e15},
            {"role": "assistant", "content": "  ", "timestamp": 1.7e15},
            {"role": "user", "content": "hello", "timestamp": 1.7e15},
            {"role": "assistant", "content": "hi there", "timestamp": 1.7e15},
        ]})
    msgs = _session(handler).log("c1")
    assert [m.content for m in msgs] == ["hello", "hi there"]


def test_seconds_magnitude_timestamp_fails_loud():
    def handler(req):
        return _rpc_ok({"chat_log": [
            {"role": "user", "content": "hi", "timestamp": 1786387416}]})
    with pytest.raises(ChatError):
        _session(handler).log("c1")


def test_transport_errors_wrapped_in_chat_error():
    def handler(req):
        raise httpx.ConnectError("boom")
    with pytest.raises(ChatError) as exc:
        _session(handler).send("c1", "hi")
    exc_text = str(exc.value)
    assert "tok-1" not in exc_text
    assert "boom" not in exc_text


def test_token_never_in_exception_text():
    def handler(req):
        return httpx.Response(200, json={
            "jsonrpc": "2.0",
            "error": {"code": -32009, "message": "auth"}, "id": "1"})
    with pytest.raises(ChatError) as exc:
        _session(handler).send("c1", "hi")
    assert "tok-1" not in str(exc.value)
