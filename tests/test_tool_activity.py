import json


def _events(result):
    d = result.to_dict()
    evs = []
    for action in d.get("action", []):
        if isinstance(action, dict) and "SWML" in action:
            for step in action["SWML"].get("sections", {}).get("main", []):
                if isinstance(step, dict) and "user_event" in step:
                    evs.append(step["user_event"].get("event", {}))
    return evs


def test_tool_call_emits_tool_activity():
    from experiences.guacamole.agent import GuacamoleAgent
    a = GuacamoleAgent()
    raw = {"global_data": {"current_step": "taking_order", "order_state":
        {"items": [], "total": 0, "subtotal": 0, "tax": 0,
         "order_number": None, "item_count": 0}}}
    handler = a._tool_registry.get_function("add_item").handler
    result = handler({"item_name": "beef taco", "quantity": 2}, raw)
    acts = [e for e in _events(result) if e.get("type") == "tool_activity"]
    assert len(acts) == 1, _events(result)
    act = acts[0]
    assert act["name"] == "add_item"
    assert act["args"]["item_name"] == "beef taco"
    assert act["result"]  # non-empty spoken response
    assert act["step"] == "taking_order"


def test_tools_catalog_has_source(client):
    from experiences.registry import get
    for t in get("guacamole")["tools"]:
        assert t["name"] and t["description"]
        assert "def " in t["source"] or "@self.tool" in t["source"]
