"""Healthcare Front Desk (Riverside): Ava's behaviour, the hosting rules, and the routes.

No test reaches SignalWire: the gateway and handoff router are built for real
(constructing them opens no connection) and every request that would leave the
process is refused before it does, or the client is replaced.
"""
import json
import threading
from unittest.mock import MagicMock

import pytest

from experiences.riverside import agent as ava
from experiences.riverside import hosting
from experiences.riverside.hosting import TryitRiverside, hub, root_of

HOUSE = {"space": "house.signalwire.com", "project_id": "house-p", "token": "house-t"}


@pytest.fixture(autouse=True)
def _clean_state():
    ava.EVENTS.clear()
    yield
    ava.EVENTS.clear()


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setenv("SWML_BASIC_AUTH_USER", "u")
    monkeypatch.setenv("SWML_BASIC_AUTH_PASSWORD", "p")
    return TryitRiverside()


@pytest.fixture
def configured(monkeypatch):
    """The hub bound to settings that carry house creds and a public URL."""
    from config import Settings
    s = Settings(sw_host=HOUSE["space"], project_id=HOUSE["project_id"], token=HOUSE["token"],
                 app_url="https://showcase.example.com", swml_auth_password="pw")
    hub.configure(s)
    yield s
    hub.configure(Settings())


def tool(agent, name):
    return agent._tool_registry.get_function(name).handler


# ---- Ava ---------------------------------------------------------------------

@pytest.mark.parametrize("typed", ["1988-03-04", "3/4/1988", "03-04-1988", "3/4/88", "March 4th, 1988",
                                   "Mar 4 1988", "4 March 1988", " march  4,1988 "])
def test_dob_formats_normalise_to_iso(typed):
    assert ava.normalize_dob(typed) == "1988-03-04"


def test_unparseable_dob_is_returned_untouched():
    assert ava.normalize_dob("sometime in spring") == "sometime in spring"
    assert ava.normalize_dob("") == ""


def test_lookup_finds_the_patient_whatever_format_the_dob_was_typed_in(agent):
    raw = {"call_id": "c1", "global_data": {"patient": {"full_name": "Nick Smith", "dob": "March 4th, 1988"}}}
    result = tool(agent, "lookup_patient")({}, raw).to_dict()
    assert "Record found" in result["response"]
    assert {"set_global_data": {"record": ava.PATIENTS[("nick smith", "1988-03-04")]}} in result["action"]


def test_any_name_and_dob_get_a_stable_record_from_code(agent):
    """Demo rule: every visitor can be looked up. The record comes from code, the same each time."""
    raw = {"call_id": "c1", "global_data": {"patient": {"full_name": "Jane Q Public", "dob": "1/1/1990"}}}
    first = tool(agent, "lookup_patient")({}, raw).to_dict()
    again = tool(agent, "lookup_patient")({}, raw).to_dict()
    assert "Record found" in first["response"] and first == again
    record = next(a["set_global_data"]["record"] for a in first["action"] if "set_global_data" in a)
    assert record["patient_id"].startswith("RFH-") and record["insurance"] in ava.INSURERS


def test_double_booking_is_refused_by_code(agent):
    raw = {"call_id": "c1", "global_data": {"session": "s1"}}
    first = tool(agent, "book_appointment")({"slot": "Thursday at 2 PM"}, raw).to_dict()
    assert first["response"] == "Booked for Thursday at 2 PM."
    assert {"set_global_data": {"appointment": "Thursday at 2 PM"}} in first["action"]
    # The other medium sees the same global data and must not book again.
    raw["global_data"]["appointment"] = "Thursday at 2 PM"
    again = tool(agent, "book_appointment")({"slot": "Thursday at 2 PM"}, raw).to_dict()
    assert "Already booked" in again["response"]
    assert [e["name"] for e in ava.EVENTS["s1"]] == ["book_appointment"]   # logged once


def test_steps_branch_from_triage(agent):
    steps = {s.name: s.to_dict() for s in agent._contexts_builder.get_context("default")._steps.values()}
    assert list(steps) == ["intake", "verify", "triage", "upcoming", "reschedule", "care_team", "schedule", "wrap_up"]
    assert steps["triage"]["valid_steps"] == [] and steps["triage"]["functions"] == ["route_request"]
    assert steps["upcoming"]["valid_steps"] == ["reschedule", "wrap_up"]
    for branch in ("reschedule", "care_team", "schedule"):
        assert steps[branch]["valid_steps"] == ["wrap_up"], branch
    assert steps["verify"]["valid_steps"] == ["triage"]
    dob = next(q for q in steps["intake"]["gather_info"]["questions"] if q["key"] == "dob")
    assert "confirm" not in dob


@pytest.mark.parametrize("request_", ["upcoming", "reschedule", "care_team", "schedule"])
def test_route_request_logs_and_changes_step(agent, request_):
    raw = {"call_id": "c1", "global_data": {"session": "s1"}}
    result = tool(agent, "route_request")({"request": request_}, raw).to_dict()
    assert {"change_step": request_} in result["action"]
    assert ava.EVENTS["s1"][0]["name"] == "route_request" and ava.EVENTS["s1"][0]["result"] == {"step": request_}


def test_route_request_rejects_unknown_values(agent):
    raw = {"call_id": "c1", "global_data": {"session": "s1"}}
    result = tool(agent, "route_request")({"request": "refill"}, raw).to_dict()
    assert "action" not in result and "upcoming, reschedule, care_team, schedule" in result["response"]
    assert "s1" not in ava.EVENTS


def test_upcoming_is_stable_and_known_patients_fixed():
    assert ava.upcoming_for("Nick Smith".lower(), "1988-03-04") == "Tuesday the 8th at 10 AM with Dr. Phil"
    assert ava.upcoming_for("maria lopez", "1975-11-21") == "Monday the 7th at 1 PM with Dr. Oz"
    assert ava.upcoming_for("jane q public", "1990-01-01") == ava.upcoming_for("jane q public", "1990-01-01")


def test_get_upcoming_appointment_reads_the_record(agent):
    raw = {"call_id": "c1", "global_data": {"patient": {"full_name": "Nick Smith", "dob": "3/4/88"}}}
    result = tool(agent, "get_upcoming_appointment")({}, raw).to_dict()
    assert "Tuesday the 8th at 10 AM with Dr. Phil" in result["response"]
    assert {"set_global_data": {"upcoming": "Tuesday the 8th at 10 AM with Dr. Phil"}} in result["action"]


def test_reschedule_refuses_a_second_move(agent):
    raw = {"call_id": "c1", "global_data": {"session": "s1"}}
    first = tool(agent, "reschedule_appointment")({"slot": "Friday at 3:30 PM"}, raw).to_dict()
    assert first["response"] == "Rescheduled to Friday at 3:30 PM."
    raw["global_data"]["appointment"] = "Friday at 3:30 PM"
    again = tool(agent, "reschedule_appointment")({"slot": "Friday at 3:30 PM"}, raw).to_dict()
    assert "Already moved" in again["response"]
    assert [e["name"] for e in ava.EVENTS["s1"]] == ["reschedule_appointment"]


def test_care_team_relays_and_never_answers(agent):
    raw = {"call_id": "c1", "global_data": {"session": "s1"}}
    first = tool(agent, "message_care_team")({"question": "Can I take ibuprofen?"}, raw).to_dict()
    assert "nurse" in first["response"] and ava.CARE_CALLBACK in first["response"]
    assert "do not answer" in first["response"]
    raw["global_data"]["care_message"] = "Can I take ibuprofen?"
    again = tool(agent, "message_care_team")({"question": "Can I take ibuprofen?"}, raw).to_dict()
    assert "Already sent" in again["response"]
    assert [e["name"] for e in ava.EVENTS["s1"]] == ["message_care_team"]


def test_care_team_uses_the_patients_own_doctor_without_an_upcoming_lookup(agent):
    raw = {"call_id": "c1", "global_data": {"patient": {"full_name": "Maria Lopez", "dob": "11/21/1975"}}}
    result = tool(agent, "message_care_team")({"question": "Can I take ibuprofen?"}, raw).to_dict()
    assert "Dr. Oz's nurse" in result["response"]


def test_check_availability_filters_by_time_of_day(agent):
    result = tool(agent, "check_availability")({"time_of_day": "morning"}, {"call_id": "c1"}).to_dict()
    assert "Tuesday the 1st at 9 AM" in result["response"] and "Thursday" not in result["response"]


@pytest.mark.parametrize("name,args,expect", [
    ("lookup_patient", {}, "Record found"),
    ("check_availability", {"time_of_day": "morning"}, "Tuesday the 1st at 9 AM"),
    ("book_appointment", {"slot": "Tuesday the 1st at 9 AM"}, "Booked for Tuesday"),
    ("get_upcoming_appointment", {}, "Upcoming appointment"),
    ("reschedule_appointment", {"slot": "Friday at 3:30 PM"}, "Rescheduled to Friday"),
    ("message_care_team", {"question": "Can I take ibuprofen?"}, "nurse"),
    ("route_request", {"request": "care_team"}, "Routing"),
])
def test_every_tool_works_through_the_real_swaig_route(client, name, args, expect):
    """Regression (2026-11-12 live): the mixin's tool wrapper broke typed @AgentBase.tool handlers
    on the HTTP route ("missing 1 required positional argument: 'args'") while direct calls passed."""
    a = client.app.state.agents["healthcare"]
    tok = a._create_tool_token(name, "chat-R1")
    body = {"function": name, "argument": {"parsed": [args]}, "call_id": "chat-R1",
            "conversation_type": "chat", "conversation_id": "chat-R1",
            "global_data": {"session": "chat-R1",
                            "patient": {"full_name": "Nick Smith", "dob": "3/4/88"}}}
    r = client.post(f"/agents/healthcare/swaig/?__token={tok}", json=body,
                    auth=a.get_basic_auth_credentials())
    assert r.status_code == 200
    assert expect in r.json()["response"], r.text
    assert ava.EVENTS["chat-R1"][-1]["name"] == name


def test_summary_uses_the_global_data_record_not_the_models(agent):
    raw = {"call_id": "c1", "global_data": {
        "session": "s2", "patient": {"full_name": "Nick Smith", "dob": "3/4/88"},
        "record": {"patient_id": "RFH-10422", "insurance": "UnitedHealthcare"},
        "appointment": "Friday at 3:30 PM"}}
    # The model invented a patient; code must overwrite it.
    agent.on_summary({"reason": "blood work", "patient": "John Doe", "patient_id": "X"}, raw)
    post = [e for e in ava.EVENTS["s2"] if e["kind"] == "post"][0]
    assert post["summary"] == {"reason": "blood work", "patient": "Nick Smith", "patient_id": "RFH-10422",
                               "insurance": "UnitedHealthcare", "appointment": "Friday at 3:30 PM"}


def test_voice_summary_keeps_the_transcript_and_wakes_the_handoff(agent, configured):
    raw = {"call_id": "c1", "global_data": {"session": "s3"}, "call_log": [
        {"role": "system", "content": "prompt"}, {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"}, {"role": "assistant", "content": None}]}
    agent.on_summary({}, raw)
    assert hub.transcripts["s3"] == [{"medium": "voice", "messages": [
        {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]}]
    assert hub.voice_done["s3"].is_set()


def test_chat_summary_is_not_a_voice_leg(agent, configured):
    agent.on_summary({}, {"conversation_type": "chat", "global_data": {"session": "s4"}})
    assert "s4" not in hub.transcripts


def test_hard_stop_is_in_seconds(agent):
    # "5m" ended calls about 9 s in (wire-proven 2026-11-10).
    swml = agent._render_swml()
    assert '"hard_stop_time": "300s"' in swml


def test_the_shared_post_prompt_sink_is_skipped(agent):
    assert agent.owns_post_prompt is True


def test_events_are_bounded():
    for i in range(ava.MAX_SESSIONS + 5):
        ava.log_event({"call_id": f"s{i}"}, "tool", "x")
    assert len(ava.EVENTS) == ava.MAX_SESSIONS and "s0" not in ava.EVENTS
    for _ in range(ava.MAX_EVENTS + 10):
        ava.log_event({"call_id": "busy"}, "tool", "x")
    assert len(ava.EVENTS["busy"]) == ava.MAX_EVENTS


# ---- debug events: chat and voice send different shapes ------------------------------

def test_debug_event_from_a_chat_names_the_step_by_index(agent):
    agent._on_debug("step_change", {"new_step": 1, "call_id": "chat-abc.1", "trigger": "gather"})
    assert ava.EVENTS["chat-abc"] == [{**ava.EVENTS["chat-abc"][0], "kind": "step", "name": "verify",
                                       "trigger": "gather"}]


def test_debug_event_from_a_call_carries_the_step_name(agent):
    hub.call_session["call-7"] = "chat-xyz"
    agent._on_debug("unknown", {"call_info": {"call_id": "call-7"},
                                "step_change": {"to_step": "schedule", "trigger": "criteria"}})
    assert ava.EVENTS["chat-xyz"][0]["name"] == "schedule"


def test_other_debug_events_are_ignored(agent):
    agent._on_debug("barge", {"call_id": "c1"})
    agent._on_debug("step_change", {"new_step": 99, "call_id": "c1"})
    assert ava.EVENTS == {}


# ---- per_request: sessions, handoff, earlier legs ------------------------------------

def voice_body(call_id, handle=None, nonce=None, **extra):
    uv = {k: v for k, v in (("chat_handle", handle), ("handoff_nonce", nonce)) if v}
    return {"call": {"call_id": call_id}, "vars": {"userVariables": uv}, **extra}


def test_per_request_keeps_a_voice_legs_session_across_swaig_and_summary(agent, configured):
    entry = hub.entry()
    handle = entry.gateway.mint_handle("chat-abc.1")
    first = MagicMock()
    agent._per_request({}, voice_body("call-1", handle, "nonce-1"), {}, first)
    assert hub.call_session["call-1"] == "chat-abc"
    first.set_global_data.assert_called_once_with({"session": "chat-abc"})
    assert "nonce-1" in entry.handoff._nonces          # the call is a capability for this conversation
    assert entry.handoff._nonces["nonce-1"].conversation_id == "chat-abc"

    # A tool call and the summary carry no handle: they keep the session and do no hand-over work.
    for follow_up in ({"call_id": "call-1", "function": "lookup_patient"},
                      {"call_id": "call-1", "post_prompt_data": {}}):
        later = MagicMock()
        agent._per_request({}, follow_up, {}, later)
        later.set_global_data.assert_not_called()
        later.prompt_add_section.assert_not_called()
        assert hub.call_session["call-1"] == "chat-abc"


def test_per_request_chat_leg_uses_the_conversation_root(agent, configured):
    req = MagicMock()
    agent._per_request({}, {"conversation_type": "chat", "conversation_id": "chat-q.2"}, {}, req)
    req.set_global_data.assert_called_once_with({"session": "chat-q"})


def test_per_request_without_a_gateway_still_gives_the_call_its_own_session(agent):
    hub.configure(type("S", (), {"house_creds": None, "app_url": ""})())
    req = MagicMock()
    agent._per_request({}, voice_body("call-2", "whatever", "n"), {}, req)
    req.set_global_data.assert_called_once_with({"session": "call-2"})


def test_per_request_hands_earlier_legs_to_the_next_one(agent, configured):
    hub.transcripts["chat-abc"] = [{"medium": "chat", "messages": [
        {"role": "user", "content": "I'm Nick Smith"}, {"role": "assistant", "content": "Thanks Nick"}]}]
    ava.log_event({"call_id": "chat-abc"}, "tool", "lookup_patient",
                  args={"full_name": "Nick Smith", "dob": "3/4/88"}, result={"patient_id": "RFH-10422"})
    handle = hub.entry().gateway.mint_handle("chat-abc.1")
    req = MagicMock()
    agent._per_request({}, voice_body("call-3", handle), {}, req)
    req.set_global_data.assert_called_once_with({
        "session": "chat-abc", "patient": {"full_name": "Nick Smith", "dob": "3/4/88"},
        "record": {"patient_id": "RFH-10422"}})
    title, body = req.prompt_add_section.call_args.args
    assert title == "Earlier in this conversation" and "[chat] user: I'm Nick Smith" in body
    req._contexts_builder.get_context("default").set_initial_step.assert_called_once_with("triage")
    assert [e["trigger"] for e in ava.EVENTS["chat-abc"] if e["kind"] == "step"] == ["picked_up"]


def test_per_request_skips_to_wrap_up_once_booked(agent, configured):
    hub.transcripts["chat-b"] = [{"medium": "chat", "messages": []}]
    ava.log_event({"call_id": "chat-b"}, "tool", "book_appointment", args={"slot": "Friday at 3:30 PM"})
    req = MagicMock()
    agent._per_request({}, voice_body("call-4", hub.entry().gateway.mint_handle("chat-b.1")), {}, req)
    req._contexts_builder.get_context("default").set_initial_step.assert_called_once_with("wrap_up")


def test_the_gateway_and_handoff_are_one_instance_for_routes_and_agent(configured):
    assert hub.entry() is hub.entry()
    assert hub.entry().handoff.gateway is hub.entry().gateway


def test_the_hub_needs_house_creds_and_a_public_url():
    from config import Settings
    hub.configure(Settings(app_url="https://x.example"))
    with pytest.raises(hosting.RiversideUnavailable):
        hub.entry()
    hub.configure(Settings(sw_host="h.signalwire.com", project_id="p", token="t"))
    with pytest.raises(hosting.RiversideUnavailable):
        hub.entry()


def test_root_of_strips_every_leg_suffix():
    assert root_of("chat-abc") == "chat-abc" and root_of("chat-abc.2") == "chat-abc"
    assert root_of("chat-abc.1.1") == "chat-abc" and root_of("") == ""


def test_bounded_forgets_the_least_recently_written():
    b = hosting.Bounded(2)
    b["a"], b["b"], b["a"], b["c"] = 1, 2, 3, 4
    assert list(b) == ["a", "c"]
    assert b.setdefault("c", 9) == 4 and isinstance(b.setdefault("d", threading.Event()), threading.Event)


# ---- code panel anchors --------------------------------------------------------------

def test_code_anchors_point_at_the_right_lines():
    m = hosting.code_map()
    lines = m["source"].splitlines()
    a = m["anchors"]
    assert set(a) == {"role", "step:intake", "step:verify", "step:triage", "step:upcoming", "step:reschedule",
                      "step:care_team", "step:schedule", "step:wrap_up", "lookup_patient", "route_request", "check_availability",
                      "book_appointment", "get_upcoming_appointment", "reschedule_appointment",
                      "message_care_team", "post_prompt"}

    def text(name):
        start, end = a[name]
        return "\n".join(lines[start - 1:end])

    assert text("role").lstrip().startswith("self.prompt_add_section(")
    assert '"Role"' in text("role") and "Style" not in text("role")
    for step in ("intake", "verify", "triage", "upcoming", "reschedule", "care_team", "schedule", "wrap_up"):
        block = text(f"step:{step}")
        assert block.lstrip().startswith(f'ctx.add_step("{step}")'), step
        assert block.count("add_step(") == 1
    assert "add_gather_question(key=\"dob\"" in text("step:intake")        # the whole chain, not its first line
    assert "set_end" not in text("step:wrap_up")   # set_end drops step mode, and Ava would forget her script
    assert text("lookup_patient").lstrip().startswith('@AgentBase.tool(name="lookup_patient")')
    assert text("book_appointment").rstrip().endswith('update_global_data({"appointment": slot})')
    assert text("post_prompt").lstrip().startswith("def on_summary")


# ---- routes ----------------------------------------------------------------------------

@pytest.fixture
def house(client):
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = HOUSE["space"], HOUSE["project_id"], HOUSE["token"]
    return s


def test_riverside_is_a_hosted_house_only_voice_and_chat_entry():
    from experiences.registry import get
    e = get("healthcare")
    assert e["live"] and e["hosted_ui"] and e["house_only"] and e["channel"] == "voice+chat"
    assert e["route"] == "/agents/healthcare" and e["tool_count"] == 7
    assert isinstance(e["agent_factory"](), TryitRiverside)


def test_the_agent_is_registered_at_its_route(client):
    assert isinstance(client.app.state.agents["healthcare"], TryitRiverside)
    assert client.get("/agents/healthcare").status_code in (200, 401)   # SWML behind basic auth


def test_post_prompt_url_is_left_to_the_sdk(client):
    assert not getattr(client.app.state.agents["healthcare"], "_post_prompt_url_override", None)
    assert getattr(client.app.state.agents["guacamole"], "_post_prompt_url_override", None)


def test_config_returns_the_gateway_url_and_a_pk_key(client):
    r = client.get("/api/healthcare/config")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["gatewayUrl"] == "https://showcase.example.com/api/healthcare/chat"
    assert body["chatKey"].startswith("pk_") and r.headers["cache-control"] == "no-store"


def test_config_key_comes_from_the_environment_when_set(monkeypatch, tmp_path):
    monkeypatch.setenv("RIVERSIDE_CHAT_KEY", "pk_fixed")
    from config import Settings
    hub.configure(Settings())
    assert hub.key == "pk_fixed"


def test_code_returns_source_and_anchors(client):
    body = client.get("/api/healthcare/code").json()
    assert body["source"].startswith('"""\nAva, the front desk assistant')
    assert body["anchors"]["step:verify"][0] < body["anchors"]["step:triage"][0]


def test_agent_source_imports_no_showcase_code():
    src = json.dumps(hosting.code_map()["source"])
    for needle in ("experiences", "ShowcaseAgentMixin", "from routes", "import db"):
        assert needle not in src


def test_events_without_a_gateway_is_503_not_a_crash(client):
    r = client.get("/api/healthcare/events?handle=x")
    assert r.status_code == 503 and "SignalWire Space" in r.json()["error"]


def test_events_404_for_a_bad_handle(client, house):
    for handle in ("", "garbage", "pk_x:y:z"):
        r = client.get("/api/healthcare/events", params={"handle": handle})
        assert r.status_code == 404, handle
        assert r.json() == {"error": "unknown conversation"}


def test_events_for_a_good_handle_returns_events_and_legs(client, house):
    handle = hub.entry().gateway.mint_handle("chat-abc.1")
    ava.log_event({"call_id": "chat-abc"}, "step", "intake")
    hub.transcripts["chat-abc"] = [{"medium": "chat", "messages": []}, {"medium": "voice", "messages": []}]
    r = client.get("/api/healthcare/events", params={"handle": handle})
    assert r.status_code == 200
    body = r.json()
    assert [e["name"] for e in body["events"]] == ["intake"] and body["legs"] == ["chat", "voice"]


def test_a_handle_from_another_process_is_not_accepted(client, house):
    other = hosting.Hub()
    other.settings, other.key = hub.settings, "pk_other"
    foreign = other.entry().gateway.mint_handle("chat-abc")
    assert client.get("/api/healthcare/events", params={"handle": foreign}).status_code == 404


@pytest.mark.parametrize("path", ["/api/healthcare/chat", "/api/healthcare/chat/",
                                  "/api/healthcare/chat/escalate", "/api/healthcare/chat/handoff",
                                  "/api/healthcare/chat/say"])
def test_chat_paths_503_without_house_creds(client, path):
    r = client.post(path, json={"method": "chat"})
    assert r.status_code == 503 and "SignalWire Space" in r.json()["error"]


@pytest.mark.parametrize("path", ["/api/healthcare/chat", "/api/healthcare/chat/"])
def test_the_bare_and_slashed_gateway_path_reach_the_sdk_gateway(client, house, path):
    # Wrong key: the SDK's own answer proves the request reached ChatGateway, with no upstream call.
    r = client.post(path, json={"method": "chat", "message": "hi"}, headers={"Authorization": "Bearer pk_wrong"})
    assert r.status_code == 401, r.text
    ok = client.post(path, json={"method": "bogus"}, headers={"Authorization": f"Bearer {hub.key}"})
    assert ok.status_code == 400


def test_handoff_routes_reach_the_sdk_router(client, house):
    r = client.post("/api/healthcare/chat/escalate", json={"handle": "nope"},
                    headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/healthcare/chat/handoff", json={"nonce": "unknown"},
                    headers={"Origin": "https://showcase.example.com"})
    assert r.status_code in (400, 404, 409, 410)


def test_chat_turns_are_rate_limited_per_ip(client, house):
    house.chat_ip_rate_limit = 1   # the limiters are built from settings on first use
    hdr = {"Authorization": "Bearer pk_wrong"}
    assert client.post("/api/healthcare/chat", json={"method": "chat"}, headers=hdr).status_code == 401
    assert client.post("/api/healthcare/chat", json={"method": "chat"}, headers=hdr).status_code == 429
    # Only turns count: a log or end request is never refused for volume.
    assert client.post("/api/healthcare/chat", json={"method": "end"}, headers=hdr).status_code == 401


def test_chat_can_be_switched_off(client, house):
    house.chat_enabled = False
    assert client.post("/api/healthcare/chat", json={"method": "chat"}).status_code == 503


def test_an_oversized_chat_body_is_refused_unread(client, house):
    r = client.post("/api/healthcare/chat", content=b"x" * (70 * 1024),
                    headers={"Authorization": f"Bearer {hub.key}", "Content-Type": "application/json"})
    assert r.status_code == 413


def test_the_token_for_healthcare_mints_on_the_house_space(client, house, monkeypatch):
    from swx import provision
    seen = {}
    monkeypatch.setattr(provision, "client_for", lambda creds: seen.setdefault("creds", creds) or object())
    monkeypatch.setattr(provision, "_ensure_handler_with_client",
                        lambda c, name, url, prefer_video, allow_repoint=True: {
                            "resource_id": "r", "address_id": "a", "address": f"/public/{name}"})
    monkeypatch.setattr(provision, "mint_guest_token", lambda creds, address_id: "guest-token")
    r = client.get("/api/token/healthcare")
    assert r.status_code == 200 and r.json()["token"] == "guest-token"
    assert r.json()["address"] == "/public/showcase-healthcare" and seen["creds"] == HOUSE


# ---- progress and handoff resume for any front-desk request --------------------------

def test_progress_marks_resolved_requests():
    ava.log_event({"call_id": "s1"}, "tool", "lookup_patient",
                  args={"full_name": "Nick Smith", "dob": "3/4/88"}, result={"patient_id": "RFH-10422"})
    assert not hosting.progress("s1").get("resolved")
    ava.log_event({"call_id": "s1"}, "tool", "message_care_team", args={"question": "Is my refill ready?"})
    state = hosting.progress("s1")
    assert state["resolved"] and state["care_message"] == "Is my refill ready?"


def test_progress_reads_upcoming_only_resolved_at_the_upcoming_step():
    ava.log_event({"call_id": "s2"}, "step", "reschedule")
    ava.log_event({"call_id": "s2"}, "tool", "get_upcoming_appointment", args={}, result={"upcoming": "Monday 9 AM"})
    assert not hosting.progress("s2").get("resolved")
    ava.log_event({"call_id": "s3"}, "step", "upcoming")
    ava.log_event({"call_id": "s3"}, "tool", "get_upcoming_appointment", args={}, result={"upcoming": "Monday 9 AM"})
    assert hosting.progress("s3")["resolved"]


def test_handoff_resumes_at_triage_or_wrap_up(agent, configured):
    hub.transcripts["chat-t"] = [{"medium": "chat", "messages": []}]
    ava.log_event({"call_id": "chat-t"}, "tool", "lookup_patient",
                  args={"full_name": "Nick Smith", "dob": "3/4/88"}, result={"patient_id": "RFH-10422"})
    req = MagicMock()
    agent._per_request({}, voice_body("call-t", hub.entry().gateway.mint_handle("chat-t.1")), {}, req)
    req._contexts_builder.get_context("default").set_initial_step.assert_called_once_with("triage")
    ava.log_event({"call_id": "chat-t"}, "tool", "message_care_team", args={"question": "refill?"})
    req = MagicMock()
    agent._per_request({}, voice_body("call-t2", hub.entry().gateway.mint_handle("chat-t.2")), {}, req)
    req._contexts_builder.get_context("default").set_initial_step.assert_called_once_with("wrap_up")


def test_progress_upcoming_answered_then_wrap_up_is_resolved():
    ava.log_event({"call_id": "u1"}, "tool", "lookup_patient", args={"full_name": "N S", "dob": "3/4/88"})
    ava.log_event({"call_id": "u1"}, "step", "upcoming")
    ava.log_event({"call_id": "u1"}, "tool", "get_upcoming_appointment", args={}, result={"upcoming": "Monday 9 AM"})
    ava.log_event({"call_id": "u1"}, "step", "wrap_up")
    assert hosting.progress("u1")["resolved"]


def test_progress_upcoming_then_reschedule_is_not_resolved():
    ava.log_event({"call_id": "u2"}, "tool", "lookup_patient", args={"full_name": "N S", "dob": "3/4/88"})
    ava.log_event({"call_id": "u2"}, "tool", "get_upcoming_appointment", args={}, result={"upcoming": "Monday 9 AM"})
    ava.log_event({"call_id": "u2"}, "step", "reschedule")
    assert not hosting.progress("u2").get("resolved")


def test_progress_reschedule_is_resolved():
    ava.log_event({"call_id": "u3"}, "tool", "reschedule_appointment", args={"slot": "Friday 3 PM"})
    state = hosting.progress("u3")
    assert state["resolved"] and state["appointment"] == "Friday 3 PM"
