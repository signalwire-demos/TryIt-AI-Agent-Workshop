import json
from pathlib import Path

import pytest

from experiences.order_desk.agent import OrderDeskAgent, root_for
from experiences.order_desk.store import ConversationStore


@pytest.fixture
def agent():
    return OrderDeskAgent(store=ConversationStore())


def test_prompt_keeps_brians_rules(agent):
    text = json.dumps(agent.get_prompt() if hasattr(agent, "get_prompt") else agent._render_swml())
    assert "Always call lookup_order" in text
    assert "Never guess an order number" in text
    assert "only handle order status" in text


def test_orders_file_has_brians_three():
    data = json.loads((Path("experiences/order_desk/orders.json")).read_text())
    assert set(data) == {"4417", "5120", "6001"}


def test_lookup_remembers_facts_from_chat_shaped_raw(agent):
    out = agent._lookup({"order_number": "4417"}, {"conversation_id": "chat-order_desk-abc.2"})
    assert "out for delivery" in json.dumps(out.to_dict() if hasattr(out, "to_dict") else out)
    assert agent.store.known("chat-order_desk-abc") == {
        "order_number": "4417", "address": "12 Bridge Street, Bristol",
        "status": "out for delivery", "eta": "today before 6pm"}


def test_lookup_remembers_facts_from_voice_shaped_raw(agent):
    raw = {"call_id": "call-1", "vars": {"userVariables": {"handoff_root": "chat-order_desk-abc"}}}
    agent._lookup({"order_number": "5120"}, raw)
    assert agent.store.known("chat-order_desk-abc")["order_number"] == "5120"


def test_root_for_prefers_handoff_then_conversation_then_call():
    assert root_for({"vars": {"userVariables": {"handoff_root": "r"}}, "conversation_id": "x"}) == "r"
    # userVariables still win over global_data: the dial's own assertion is
    # the most specific thing the request carries.
    assert root_for({"vars": {"userVariables": {"handoff_root": "r"}},
                     "global_data": {"handoff_root": "g"}}) == "r"
    # global_data beats conversation_id: _inject_context seeds it from the
    # config_url query param on every chat conversation, so it does not
    # depend on the Chat API's SWAIG envelope carrying conversation_id.
    assert root_for({"global_data": {"handoff_root": "g"}, "conversation_id": "x"}) == "g"
    assert root_for({"conversation_id": "x.4"}) == "x"
    assert root_for({"call_id": "c"}) == "c"
    assert root_for({}) is None


def test_unknown_order_declines_without_facts(agent):
    out = agent._lookup({"order_number": "9999"}, {"conversation_id": "z"})
    assert "No order 9999" in json.dumps(out.to_dict() if hasattr(out, "to_dict") else out)
    assert agent.store.known("z") == {}


def test_continue_in_chat_says_hangs_up_and_emits_handoff(agent):
    agent.store.remember("chat-order_desk-abc", order_number="4417")
    raw = {"call_id": "call-1", "vars": {"userVariables": {"handoff_root": "chat-order_desk-abc"}}}
    result = agent._continue_in_chat({"reason": "send the tracking link"}, raw)
    d = result.to_dict()
    actions = json.dumps(d.get("action", []))
    assert "moving us to chat" in actions.lower()
    assert '"hangup"' in actions
    assert '"type": "handoff"' in actions and '"to": "chat"' in actions
    assert "chat-order_desk-abc" in actions


def test_dynamic_config_injects_known_context(agent):
    agent.store.remember("chat-order_desk-abc", order_number="4417", address="12 Bridge Street, Bristol")
    agent.store.capture("chat-order_desk-abc", "chat", "Asked about 4417.")
    captured = {}

    class Fake:
        def prompt_add_section(self, title, body="", bullets=None):
            captured[title] = body + " " + " ".join(bullets or [])
        def set_global_data(self, d): captured["gd"] = d
        def update_global_data(self, d): captured["gd"] = d

    agent._inject_context({"handoff": "chat-order_desk-abc"}, {}, {}, Fake())
    body = captured["What you already know"]
    assert "4417" in body
    # Live wire, 2026-09-16: with only "Do not ask again ..." here, the Rules
    # section won and the agent still asked for the order number it had been
    # handed. The section now tells the agent what to DO with the number.
    assert "continuing with order 4417" in body
    assert "do not ask for anything listed above" in body
    assert captured["gd"]["handoff_root"] == "chat-order_desk-abc"


def test_dynamic_config_reads_voice_user_variables(agent):
    agent.store.remember("chat-order_desk-abc", order_number="5120")
    captured = {}

    class Fake:
        def prompt_add_section(self, title, body="", bullets=None): captured[title] = body
        def set_global_data(self, d): captured["gd"] = d
        def update_global_data(self, d): captured["gd"] = d

    agent._inject_context({}, {"vars": {"userVariables": {"handoff_root": "chat-order_desk-abc"}}}, {}, Fake())
    assert "5120" in captured["What you already know"]


def test_dynamic_config_is_silent_when_nothing_known(agent):
    captured = {}

    class Fake:
        def prompt_add_section(self, title, body="", bullets=None): captured[title] = body
        def set_global_data(self, d): captured["gd"] = d
        def update_global_data(self, d): captured["gd"] = d

    agent._inject_context({"handoff": "nobody"}, {}, {}, Fake())
    assert "What you already know" not in captured


def test_registry_entry(client):
    from experiences import registry
    e = registry.get("order_desk")
    assert e["route"] == "/agents/order_desk"
    assert e["template"] == "order_desk.html"
    assert e["chat"] is True
    assert e["channel"] == "voice+chat"
    assert e["group"] == "AI agents at work"
    assert e["tool_count"] == 2
    assert e["positioning"] and len(e["features"]) == 3
    assert "chat-order-status" in e["source_repo"]
    r = client.get("/agents/order_desk")
    assert r.status_code in (401, 403)


def test_app_exposes_store(client):
    assert client.app.state.order_desk_store is not None


def test_rules_name_the_injected_section_as_the_exception(agent):
    """The "never guess an order number, ask for it" rule read as an absolute
    on the wire (2026-09-16): the handoff leg had the number in "What you
    already know" and the agent asked for it anyway. The bullets have to name
    the exception, or the injected section cannot win."""
    bullets = json.dumps(agent._render_swml())
    assert "unless the section named What you already know" in bullets
    assert "call it with that number right away" in bullets
