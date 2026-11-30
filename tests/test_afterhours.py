"""AfterHours HVAC port: agent identity, instance-scoped ticket store,
uniform-frame surfaces."""
from experiences.registry import get


def test_registry_entry():
    e = get("afterhours")
    assert e["route"] == "/agents/afterhours"
    assert e["group"] == "Real-world integrations"
    assert e["channel"] == "video" and e["live"] is True


def test_agent_builds_with_instance_store():
    a = get("afterhours")["agent_factory"]()
    b = get("afterhours")["agent_factory"]()
    assert a.get_name() == "afterhours"
    assert a.service_requests == {} and a.service_requests is not b.service_requests


def test_agent_has_the_five_tools():
    # Upstream 3936c53 replaced the seven set_* steps with set_urgency plus
    # gather_info intakes (see tests/test_afterhours_upstream_3936c53.py).
    agent = get("afterhours")["agent_factory"]()
    names = set(agent._tool_registry.get_all_functions().keys())
    assert {"start_service_request", "set_urgency", "confirm_request",
            "end_call", "cancel_flow"} <= names


def test_partial_renders(client):
    # AfterHours is now the real signalwire-demos UI (Task 7), hosted
    # verbatim in an iframe: /experiences/afterhours/partial redirects to
    # /apps/afterhours/ instead of rendering the old showcase partial.
    r = client.get("/experiences/afterhours/partial")
    assert r.status_code == 200
    assert str(r.url).endswith("/apps/afterhours/")
    assert "Wire Heating and Air" in r.text
    assert "video-container" in r.text


def test_requests_api_redacts_pii(client):
    """The dispatch board endpoint is public: it must expose ONLY id,
    issue_type, status, an abbreviated name, and the two non-PII display
    fields (is_emergency, created_at) the real board's UI sorts/renders by.
    Address, unit info, free-text description, ownership, and phone numbers
    stay server-side."""
    agent = client.app.state.agents["afterhours"]
    agent.service_requests["123456"] = {
        "id": "123456", "issue_type": "no_heat",
        "customer_name": "Pat Kowalski",
        "service_address": "742 Evergreen Terrace, Springfield",
        "unit_info": "Trane XR14, rooftop, 8 years old",
        "issue_description": "Furnace bangs and smells like gas",
        "ownership": "rent",
        "callback_primary": "+15551234567",
        "callback_alternate": "+15559876543",
        "callback_numbers": "+15551234567",
        "is_emergency": True,
        "created_at": "2026-07-22T02:00:00",
        "status": "submitted"}
    data = client.get("/api/experiences/afterhours/requests").json()
    (req,) = data["requests"]
    assert set(req) == {"id", "issue_type", "status", "customer_name",
                         "is_emergency", "created_at"}
    assert req["issue_type"] == "no_heat" and req["status"] == "submitted"
    assert req["customer_name"] == "Pat K."
    assert req["is_emergency"] is True
    assert req["created_at"] == "2026-07-22T02:00:00"
    assert data["emergency_count"] == 1 and data["total_count"] == 1
    blob = str(data)
    assert "Kowalski" not in blob
    assert "Evergreen" not in blob and "Springfield" not in blob
    assert "Trane" not in blob and "rooftop" not in blob
    assert "gas" not in blob and "Furnace" not in blob
    assert "rent" not in blob
    assert "+15551234567" not in blob and "+15559876543" not in blob


def test_requests_api_single_word_name_passthrough(client):
    agent = client.app.state.agents["afterhours"]
    agent.service_requests["654321"] = {
        "id": "654321", "issue_type": "ac_repair", "customer_name": "Pat",
        "status": "pending"}
    data = client.get("/api/experiences/afterhours/requests").json()
    names = {r["id"]: r["customer_name"] for r in data["requests"]}
    assert names["654321"] == "Pat"
