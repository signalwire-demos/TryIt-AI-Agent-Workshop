"""Handoff extensions on /api/chat/*: root exposure, leg allocation, capture."""
import pytest

import routes.chat_api as chat_api
from swx.ai_chat import ChatError
from tests.test_chat_api import FakeChat, _fake_chat, chat_client  # noqa: F401  (fixtures)


def test_root_is_session_derived(chat_client):
    r = chat_client.get("/api/chat/order_desk/root")
    assert r.status_code == 200
    assert r.json()["root"].startswith("chat-order_desk-")
    assert chat_client.get("/api/chat/order_desk/root").json() == r.json()


def test_start_without_handoff_uses_root_as_conv_id(chat_client):
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    r = chat_client.post("/api/chat/order_desk/start", json={})
    assert r.status_code == 200
    assert r.json()["conv_id"] == root
    create = [c for c in FakeChat.instances[-1].calls if c[0] == "create"][-1]
    # Fix round 3: the root is stamped on config_url for EVERY start, not
    # only handoffs. The agent seeds it into global_data from there, which
    # is what lets a chat-side SWAIG POST resolve its thread without
    # relying on the Chat API sending `conversation_id`. Only the `.N` leg
    # allocation is still handoff-specific.
    assert f"handoff={root}" in create[2]


def test_start_with_handoff_allocates_leg_and_stamps_config_url(chat_client):
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    r = chat_client.post("/api/chat/order_desk/start", json={"handoff": root})
    assert r.status_code == 200
    assert r.json()["conv_id"] == f"{root}.1"
    create = [c for c in FakeChat.instances[-1].calls if c[0] == "create"][-1]
    assert create[1] == f"{root}.1"
    assert f"handoff={root}" in create[2]


def test_start_with_foreign_handoff_is_404(chat_client):
    r = chat_client.post("/api/chat/order_desk/start", json={"handoff": "chat-order_desk-someoneelse"})
    assert r.status_code == 404


def test_start_with_handoff_over_limit_allocates_no_leg(chat_client):
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    # Exhaust the quota with a real prior turn (the same way
    # test_session_rate_limit_429_and_failures_do_not_burn_quota does)
    # rather than with a limit of 0, which is its own case below.
    chat_client.app.state.settings.chat_rate_limit = 1
    assert chat_client.post("/api/chat/order_desk/start", json={}).status_code == 200
    r = chat_client.post("/api/chat/order_desk/start", json={"handoff": root})
    assert r.status_code == 429
    store = chat_client.app.state.order_desk_store
    assert store.current_chat_id(root) == root


def test_end_with_capture_stores_summary(chat_client):
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    chat_client.post("/api/chat/order_desk/start", json={})
    r = chat_client.post("/api/chat/order_desk/end", json={"capture": True})
    assert r.status_code == 200 and r.json()["root"] == root
    store = chat_client.app.state.order_desk_store
    assert store.last_medium(root) == "chat"
    assert "Customer: hi" in store.summary(root) and "Agent: hello" in store.summary(root)


def test_end_without_capture_leaves_store_alone(chat_client):
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    chat_client.post("/api/chat/order_desk/start", json={})
    chat_client.post("/api/chat/order_desk/end", json={})
    assert chat_client.app.state.order_desk_store.last_medium(root) is None


def test_end_capture_survives_upstream_error(chat_client):
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    chat_client.post("/api/chat/order_desk/start", json={})
    FakeChat.end_errors = [ChatError(-32099, "boom")]
    r = chat_client.post("/api/chat/order_desk/end", json={"capture": True})
    assert r.status_code == 502
    store = chat_client.app.state.order_desk_store
    assert store.last_medium(root) == "chat"


def test_message_after_handoff_uses_current_leg(chat_client):
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    chat_client.post("/api/chat/order_desk/start", json={"handoff": root})
    chat_client.post("/api/chat/order_desk/message", json={"message": "where is 4417"})
    send = [c for c in FakeChat.instances[-1].calls if c[0] == "send"][-1]
    assert send[1] == f"{root}.1"


def test_zero_rate_limit_is_a_429_not_a_500(chat_client):
    """CHAT_RATE_LIMIT=0 is how an operator turns per-session chat off.
    `chat_turns` is empty then, so the old `min()` raised and the visitor
    got a 500; the answer is the same 429 any other exhausted quota gets,
    with the whole window as the retry hint."""
    chat_client.app.state.settings.chat_rate_limit = 0
    r = chat_client.post("/api/chat/order_desk/start", json={})
    assert r.status_code == 429
    window = chat_client.app.state.settings.token_rate_window_minutes
    assert r.json()["retry_after_minutes"] == window
    # The message endpoint runs the same guard.
    r2 = chat_client.post("/api/chat/order_desk/message", json={"message": "hi"})
    assert r2.status_code == 429


def test_idle_roots_are_evicted_on_any_chat_request(chat_client):
    """Spec 4.2: roots older than the chat idle timeout are evicted on
    access. Every chat endpoint goes through `_store()`, so one stale root
    plus any request is enough to prove the sweep runs. Backdated through
    the store's own `_touched` stamp rather than by patching the clock, so
    the test is deterministic and does not depend on wall time."""
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    store = chat_client.app.state.order_desk_store
    store.remember(root, order_number="4417", address="12 Oak Street")
    store.capture(root, "chat", "Customer: where is 4417")
    assert store.known(root)["order_number"] == "4417"

    store._touched[root] -= chat_api.CHAT_IDLE_TIMEOUT_S + 60
    assert chat_client.post("/api/chat/order_desk/start", json={}).status_code == 200

    assert store.known(root) == {}
    assert store.summary(root) is None
    assert root not in store._touched


def test_a_live_root_survives_the_sweep(chat_client):
    root = chat_client.get("/api/chat/order_desk/root").json()["root"]
    store = chat_client.app.state.order_desk_store
    store.remember(root, order_number="5120")
    assert chat_client.post("/api/chat/order_desk/start", json={}).status_code == 200
    assert store.known(root)["order_number"] == "5120"
