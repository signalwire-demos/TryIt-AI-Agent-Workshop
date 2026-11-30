"""Route tests for /api/chat/*. Upstream AIChatSession is faked; nothing
here touches the network. House creds are set on settings directly because
conftest's _app fixture scrubs the SIGNALWIRE_* env."""
import pytest

import routes.chat_api as chat_api
from swx.ai_chat import (ChatBusyError, ChatError, ConversationNotFound,
                         CreateResult, Message, TurnResult)


class FakeChat:
    """Programmable stand-in for AIChatSession, one class per test app."""
    instances = []
    create_error = None
    send_errors = []          # errors raised by successive send() calls
    send_events = None        # override the user_events a send() call returns
    log_error = None
    end_errors = []           # errors raised by successive end() calls

    def __init__(self, creds):
        FakeChat.instances.append(self)
        self.creds = creds
        self.calls = []

    def create(self, conv_id, config_url, *, timeout_s, reinit=False):
        self.calls.append(("create", conv_id, config_url, timeout_s, reinit))
        if FakeChat.create_error:
            raise FakeChat.create_error
        return CreateResult(status="created", initial_message="Welcome!")

    def send(self, conv_id, message, *, config_url=None, timeout_s=None):
        self.calls.append(("send", conv_id, message, config_url, timeout_s))
        if FakeChat.send_errors:
            err = FakeChat.send_errors.pop(0)
            if err:
                raise err
        events = FakeChat.send_events
        if events is None:
            events = [{"type": "tool_activity", "name": "t", "args": {}}]
        return TurnResult(text="reply!", user_events=events)

    def log(self, conv_id):
        self.calls.append(("log", conv_id))
        if FakeChat.log_error:
            raise FakeChat.log_error
        return [Message(role="user", content="hi", timestamp_s=1786387416.5),
                Message(role="assistant", content="hello", timestamp_s=1786387421.5)]

    def end(self, conv_id):
        self.calls.append(("end", conv_id))
        if FakeChat.end_errors:
            err = FakeChat.end_errors.pop(0)
            if err:
                raise err


@pytest.fixture(autouse=True)
def _fake_chat(monkeypatch):
    FakeChat.instances = []
    FakeChat.create_error = None
    FakeChat.send_errors = []
    FakeChat.send_events = None
    FakeChat.log_error = None
    FakeChat.end_errors = []
    monkeypatch.setattr(chat_api, "AIChatSession", FakeChat)
    yield


@pytest.fixture(autouse=True)
def _chat_enabled_key(monkeypatch):
    # "chat_guide" has no registry entry in this plan (that lands with a
    # real experience in a later task); fake just this one key chat-enabled
    # so these lifted tests exercise the route logic under test.
    from experiences import registry as expreg
    real_get = expreg.get
    def fake_get(key):
        if key == "chat_guide":
            return {"key": "chat_guide", "chat": True, "hidden": False, "live": True}
        return real_get(key)
    monkeypatch.setattr(expreg, "get", fake_get)


@pytest.fixture
def chat_client(client):
    s = client.app.state.settings
    s.sw_host = "house.signalwire.com"
    s.project_id = "p-1"
    s.token = "tok-1"
    return client


def test_503_when_no_house_creds(client):
    r = client.post("/api/chat/chat_guide/start")
    assert r.status_code == 503


def test_503_when_chat_disabled(chat_client):
    chat_client.app.state.settings.chat_enabled = False
    r = chat_client.post("/api/chat/chat_guide/start")
    assert r.status_code == 503


def test_503_when_no_app_url(chat_client):
    chat_client.app.state.settings.app_url = ""
    r = chat_client.post("/api/chat/chat_guide/start")
    assert r.status_code == 503


def test_503_gate_runs_before_404(chat_client):
    chat_client.app.state.settings.chat_enabled = False
    r = chat_client.post("/api/chat/nope/start")
    assert r.status_code == 503


def test_404_on_unknown_and_non_chat_keys(chat_client):
    assert chat_client.post("/api/chat/nope/start").status_code == 404
    # pathfinder exists but is not chat-enabled
    assert chat_client.post("/api/chat/pathfinder/start").status_code == 404
    # hidden entries 404 even though they are live agents
    assert chat_client.post("/api/chat/sidecar_customer/start").status_code == 404


def test_start_returns_greeting_and_uses_authed_config_url(chat_client):
    r = chat_client.post("/api/chat/chat_guide/start")
    assert r.status_code == 200
    body = r.json()
    assert body["greeting"] == "Welcome!"
    assert body["timeout_s"] == chat_api.CHAT_IDLE_TIMEOUT_S
    kind, conv_id, config_url, timeout_s, reinit = FakeChat.instances[0].calls[0]
    assert kind == "create" and reinit is True
    assert config_url.startswith("https://signalwire:")
    # The agent path, then the session-derived root: every conversation this
    # router creates carries `?handoff=<root>` so the agent can seed it into
    # global_data (see routes/chat_api.py::_context).
    assert "/agents/chat_guide?handoff=chat-chat_guide-" in config_url
    assert conv_id.startswith("chat-chat_guide-")
    # house creds flowed into the session, token never into the URL path
    assert FakeChat.instances[0].creds["project_id"] == "p-1"


def test_conv_id_is_session_scoped(chat_client, client2):
    client2.app.state.settings.sw_host = "house.signalwire.com"
    chat_client.post("/api/chat/chat_guide/start")
    client2.post("/api/chat/chat_guide/start")
    ids = [i.calls[0][1] for i in FakeChat.instances]
    assert ids[0] != ids[1]


def test_message_happy_path_forwards_events(chat_client):
    r = chat_client.post("/api/chat/chat_guide/message",
                         json={"message": "which demo for restaurants?"})
    assert r.status_code == 200
    body = r.json()
    assert body["reply"] == "reply!"
    assert body["events"][0]["type"] == "tool_activity"
    assert "resumed_fresh" not in body


def test_message_recreates_on_conversation_not_found(chat_client):
    # Wire-verified 2026-08-25: chat(config_url=...) drops that turn's
    # user_events entirely. The recreate path must pay the extra create call
    # so the first turn back still drives cards, filters, and demo pages.
    FakeChat.send_errors = [ConversationNotFound(-32001)]
    r = chat_client.post("/api/chat/chat_guide/message", json={"message": "hi"})
    assert r.status_code == 200
    assert r.json()["resumed_fresh"] is True
    kinds = [c[0] for c in FakeChat.instances[0].calls]
    assert kinds == ["send", "create", "send"]
    # the retry send carried no config_url; create already recreated it
    sends = [c for c in FakeChat.instances[0].calls if c[0] == "send"]
    assert sends[-1][3] is None


def test_message_busy_maps_to_409(chat_client):
    FakeChat.send_errors = [ChatBusyError(-32007)]
    r = chat_client.post("/api/chat/chat_guide/message", json={"message": "hi"})
    assert r.status_code == 409
    assert r.json()["busy"] is True


def test_message_upstream_error_is_502_without_codes(chat_client):
    FakeChat.send_errors = [ChatError(-32002)]
    r = chat_client.post("/api/chat/chat_guide/message", json={"message": "hi"})
    assert r.status_code == 502
    assert "-32002" not in r.text


def test_message_too_long_is_413(chat_client):
    r = chat_client.post("/api/chat/chat_guide/message",
                         json={"message": "x" * 3000})
    assert r.status_code == 413


def test_empty_message_is_422(chat_client):
    r = chat_client.post("/api/chat/chat_guide/message", json={"message": "  "})
    assert r.status_code == 422


def test_session_rate_limit_429_and_failures_do_not_burn_quota(chat_client):
    s = chat_client.app.state.settings
    s.chat_rate_limit = 2
    # a failing turn must not count against quota
    FakeChat.send_errors = [ChatError(-32003)]
    assert chat_client.post("/api/chat/chat_guide/message",
                            json={"message": "a"}).status_code == 502
    assert chat_client.post("/api/chat/chat_guide/message",
                            json={"message": "b"}).status_code == 200
    assert chat_client.post("/api/chat/chat_guide/message",
                            json={"message": "c"}).status_code == 200
    r = chat_client.post("/api/chat/chat_guide/message", json={"message": "d"})
    assert r.status_code == 429
    assert "retry_after_minutes" in r.json()


def test_global_rate_limit_429(chat_client):
    chat_client.app.state.settings.chat_global_rate_limit = 1
    assert chat_client.post("/api/chat/chat_guide/message",
                            json={"message": "a"}).status_code == 200
    assert chat_client.post("/api/chat/chat_guide/message",
                            json={"message": "b"}).status_code == 429


def test_log_replays_and_reports_last_activity(chat_client):
    r = chat_client.get("/api/chat/chat_guide/log")
    assert r.status_code == 200
    body = r.json()
    assert body["active"] is True
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["last_activity_s"] == 1786387421.5


def test_log_when_reaped_is_inactive_not_error(chat_client):
    FakeChat.log_error = ConversationNotFound(-32001)
    r = chat_client.get("/api/chat/chat_guide/log")
    assert r.status_code == 200
    assert r.json() == {"messages": [], "timeout_s": chat_api.CHAT_IDLE_TIMEOUT_S,
                        "last_activity_s": None, "active": False}


def test_end_is_idempotent(chat_client):
    assert chat_client.post("/api/chat/chat_guide/end").status_code == 200
    # Second end() call: the conversation is already gone upstream. Ending
    # twice must still report success, not surface the reap as an error.
    FakeChat.end_errors = [ConversationNotFound(-32001)]
    r = chat_client.post("/api/chat/chat_guide/end")
    assert r.status_code == 200
    assert r.json() == {"status": "ended"}
