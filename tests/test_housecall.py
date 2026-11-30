"""HouseCall port (signalwire-demos/housecall @ 80bf3a7).

What the showcase changes from upstream, each pinned here:
  - browser callers are identified by their showcase session (upstream keys
    leads by the PSTN number, which a browser call does not have), so the same
    visitor gets the returning-caller path and nobody else sees their lead;
  - no SMS or live transfer unless the operator configures them, and never
    an SMS or Trestle lookup aimed at a session id;
  - no call recording, no pinned ai_model, no admin dashboard endpoints.
"""
import json

import pytest

from experiences.housecall import config as hc_config
from experiences.housecall import state_store
from experiences.housecall.agent import caller_identity, is_phone_number
from experiences.registry import get


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("HOUSECALL_DB_PATH", str(tmp_path / "housecall.db"))
    return get("housecall")["agent_factory"]()


def _call(agent, name, args, caller="session:abc"):
    r = agent.on_function_call(name, args, {"call_id": "hc-1",
                                            "global_data": {"caller_phone": caller}})
    return r if isinstance(r, dict) else r.to_dict()


def _ai(doc):
    for section in doc["sections"]["main"]:
        if "ai" in section:
            return section["ai"]
    raise AssertionError("no ai verb")


def _post_swml(client, body):
    a = client.app.state.agents["housecall"]
    r = client.post(a.route, json=body, auth=a.get_basic_auth_credentials())
    assert r.status_code == 200, r.text
    return r.json()


# --- registry and agent shape ----------------------------------------------

def test_registry_entry():
    e = get("housecall")
    assert e["route"] == "/agents/housecall" and e["live"] is True
    assert e["template"] == "housecall.html"
    assert e["source_repo"] == "https://github.com/signalwire-demos/housecall"
    assert e["group"] == "Booking & intake"


def test_all_fourteen_tools_register(agent):
    fns = set(agent._tool_registry.get_all_functions())
    assert len(fns) == get("housecall")["tool_count"] == 14
    assert {"save_lead", "search_properties", "present_property", "next_property",
            "book_appointment", "transfer_to_agent", "summarize_conversation"} <= fns


def test_no_recording_and_no_pinned_model(agent):
    doc = json.loads(agent._render_swml())
    assert not any("record_call" in s for s in doc["sections"]["main"])
    assert "ai_model" not in _ai(doc).get("params", {})


def test_listings_are_seeded_into_the_configured_db(agent, tmp_path):
    assert (tmp_path / "housecall.db").exists()
    assert len(state_store.get_all_properties()) >= 40


def test_wait_file_is_served(client):
    assert client.get("/static/housecall/typing.mp3").status_code == 200


# --- caller identity --------------------------------------------------------

def test_caller_identity():
    assert caller_identity({"call": {"from": "+15125550100"}}) == "+15125550100"
    assert caller_identity({"call": {"from": "sip:guest@example"},
                            "vars": {"userVariables": {"showcase_session_id": "abc"}}}) == "session:abc"
    assert caller_identity({"call": {"from": "anonymous"}}) == ""
    assert is_phone_number("+15125550100") and not is_phone_number("session:abc")


def test_same_browser_session_is_greeted_as_a_returning_caller(client):
    state_store.create_lead("session:visitor-1", first_name="Riley", last_name="Chen")
    mine = json.dumps(_post_swml(client, {
        "call": {"call_id": "hc-a", "from": "sip:guest@x"},
        "vars": {"userVariables": {"showcase_session_id": "visitor-1"}}}))
    assert "Welcome back Riley" in mine
    # A different visitor never gets Riley's lead.
    theirs = json.dumps(_post_swml(client, {
        "call": {"call_id": "hc-b", "from": "sip:guest@x"},
        "vars": {"userVariables": {"showcase_session_id": "visitor-2"}}}))
    assert "Riley" not in theirs
    assert "Welcome a new caller" in theirs


# --- the tour and booking, through the real handlers ------------------------

def test_search_tour_and_booking(agent):
    r = _call(agent, "search_properties", {"city": "Austin", "price_max": 600000})
    assert "Property 1" in r["response"]
    r = _call(agent, "schedule_viewing_for_property", {})
    assert "viewing" in r["response"].lower()
    r = _call(agent, "book_appointment", {"date": "2030-03-15", "time": "2pm",
                                          "appointment_type": "viewing"})
    assert "Appointment booked" in r["response"]
    upcoming = state_store.get_upcoming_appointments_by_phone("session:abc")
    assert [a["appointment_date"] for a in upcoming] == ["2030-03-15"]


def test_browser_caller_is_never_texted_and_not_told_they_were(agent, monkeypatch):
    monkeypatch.setattr(hc_config, "SIGNALWIRE_PHONE_NUMBER", "+15125550199")
    _call(agent, "search_properties", {})
    _call(agent, "schedule_viewing_for_property", {})
    r = _call(agent, "book_appointment", {"date": "2030-04-01", "time": "10am",
                                          "appointment_type": "viewing"})
    assert "send_sms" not in json.dumps(r.get("action", []))
    assert "SMS" not in r["response"]


def test_phone_caller_is_texted_only_when_a_sender_is_configured(agent, monkeypatch):
    phone = "+15125550123"
    _call(agent, "search_properties", {}, caller=phone)
    _call(agent, "schedule_viewing_for_property", {}, caller=phone)
    r = _call(agent, "book_appointment", {"date": "2030-04-02", "time": "11am",
                                          "appointment_type": "viewing"}, caller=phone)
    assert "send_sms" not in json.dumps(r.get("action", []))       # no sender by default
    monkeypatch.setattr(hc_config, "SIGNALWIRE_PHONE_NUMBER", "+15125550199")
    _call(agent, "schedule_viewing_for_property", {}, caller=phone)
    r = _call(agent, "book_appointment", {"date": "2030-04-03", "time": "11am",
                                          "appointment_type": "viewing"}, caller=phone)
    assert "send_sms" in json.dumps(r.get("action", []))
    assert "SMS confirmation has been sent" in r["response"]


def test_transfer_is_off_unless_an_agent_phone_is_set(agent, monkeypatch):
    r = _call(agent, "transfer_to_agent", {})
    actions = json.dumps(r.get("action", []))
    assert '"transfer"' not in actions and "connect" not in actions
    assert "callback" in r["response"]
    monkeypatch.setattr(hc_config, "AGENT_PHONE", "+15125550111")
    r = _call(agent, "transfer_to_agent", {})
    assert "+15125550111" in json.dumps(r.get("action", []))


def test_trestle_never_looks_up_a_session(agent, monkeypatch):
    from experiences.housecall import agent as hc_agent
    monkeypatch.setattr(hc_config, "TRESTLE_ENRICHMENT_ENABLED", True)
    looked_up = []
    monkeypatch.setattr(hc_agent, "trestle_reverse_phone", lambda p: looked_up.append(p))
    copy = agent._create_ephemeral_copy() if hasattr(agent, "_create_ephemeral_copy") else agent
    agent._per_call_config({}, {"call": {"from": "sip:guest@x"},
                                "vars": {"userVariables": {"showcase_session_id": "s9"}}},
                           {}, copy)
    assert looked_up == []


# --- the page, and what is deliberately absent ------------------------------

def test_page_and_partial_render(client):
    r = client.get("/experiences/housecall")
    assert r.status_code == 200 and "housecall.js" in r.text
    p = client.get("/experiences/housecall/partial")
    assert 'data-demo="housecall"' in p.text and "Call Trenton" in p.text


def test_upstream_dashboard_endpoints_are_not_exposed(client):
    # Upstream's /api/leads etc. listed every caller's details unauthenticated.
    paths = client.app.openapi()["paths"]
    for path in ("/api/leads", "/api/call-log", "/api/appointments", "/api/stats"):
        assert path not in paths
