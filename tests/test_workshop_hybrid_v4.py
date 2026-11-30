"""Hybrid workshop version 4: topic state machine and governed hand-off."""
import pathlib

import pytest

from tests.fixtures.fake_search import fake_search  # noqa: F401 (fixture)
from tests.test_workshop_hybrid_versions import ai, fns, render

TOPICS = ["weather", "facts", "docs", "time", "math"]
TOOLS = {"weather": ["get_weather"], "facts": ["lookup_signalwire_fact"],
         "docs": ["search_signalwire_knowledge", "pass_to_signalwire_team"],
         "time": ["get_current_time", "get_current_date"], "math": ["calculate"]}


@pytest.fixture
def agent_cls(client, fake_search, monkeypatch):
    monkeypatch.setenv("SIGMOND_SEARCH_URL", "https://search.example")
    fake_search(results=[])
    from experiences.workshop_staging.v4_complete import HybridCompleteAgent
    return HybridCompleteAgent


def steps_of(swml):
    ctx = ai(swml)["prompt"]["contexts"]["default"]
    return {s["name"]: s for s in ctx["steps"]}


def test_steps_and_functions_follow_the_table(agent_cls):
    steps = steps_of(render(agent_cls))
    assert set(steps) == {"greeting", *TOPICS, "take_question", "save_handoff", "wrap_up"}
    assert steps["greeting"]["functions"] == []
    assert steps["take_question"]["functions"] == []
    for t in TOPICS:
        want = TOOLS[t] + ([] if "pass_to_signalwire_team" in TOOLS[t] else ["pass_to_signalwire_team"])
        assert steps[t]["functions"] == want
        assert steps[t]["valid_steps"] == [x for x in TOPICS if x != t] + ["wrap_up"]
    assert steps["greeting"]["valid_steps"] == TOPICS + ["wrap_up"]
    assert steps["save_handoff"]["functions"] == ["save_handoff"]
    for n in ("take_question", "save_handoff", "wrap_up"):
        assert steps[n]["valid_steps"] == []
    assert steps["wrap_up"]["functions"] == []


def test_every_step_function_is_registered(agent_cls):
    registered = set(fns(render(agent_cls)))
    for s in steps_of(render(agent_cls)).values():
        assert set(s["functions"]) <= registered


def test_take_question_gather(agent_cls):
    g = steps_of(render(agent_cls))["take_question"]["gather_info"]
    assert g["output_key"] == "handoff" and g["completion_action"] == "save_handoff"
    assert [(q["key"], q["question"], q["confirm"]) for q in g["questions"]] == [
        ("question", "What should the team answer?", True),
        ("contact", "What email or phone number should they reply to?", True)]


def test_pass_to_team_changes_step_and_description(agent_cls):
    agent = agent_cls()
    r = agent.pass_to_signalwire_team({}, {}).to_dict()
    assert {"change_step": "take_question"} in r["action"]
    assert {"set_global_data": {"handoff": {}}} in r["action"]
    fn = agent._tool_registry._swaig_functions["pass_to_signalwire_team"]
    assert fn.description == ("Use when the attendee asks for a person or the SignalWire team, "
                              "or wants to leave a question, or when "
                              "search_signalwire_knowledge has no answer.")


def rows():
    import db
    from models import GuideQuestion
    s = db.SessionLocal()
    try:
        return [(r.kind, r.question, r.contact) for r in s.query(GuideQuestion).all()]
    finally:
        s.close()


def saved(agent, **h):
    return agent.save_handoff({}, {"call_id": "c1", "global_data": {"handoff": h}}).to_dict()


@pytest.mark.parametrize("contact", ["ada@example.com", "+1 312 555 0100"])
def test_valid_contact_is_stored(agent_cls, contact, monkeypatch):
    monkeypatch.delenv("GUIDE_ESCALATION_WEBHOOK", raising=False)
    r = saved(agent_cls(), question="Do you do RCS?", contact=contact)
    assert {"change_step": "docs"} in r["action"]
    assert ("escalated", "Do you do RCS?", contact) in rows()


@pytest.mark.parametrize("q,contact", [("Q?", "ada at example dot com"), ("Q?", "no thanks"),
                                       ("Q?", ""), ("", "ada@example.com")])
def test_bad_hand_off_is_rejected(agent_cls, q, contact):
    before = rows()
    r = saved(agent_cls(), question=q, contact=contact)
    assert {"change_step": "docs"} in r["action"] and "Not saved" in r["response"]
    assert ("question" if not q else "contact") in r["response"]
    assert rows() == before


def test_failed_write_is_not_reported_as_saved(agent_cls, monkeypatch):
    from experiences.workshop_staging import v4_complete
    monkeypatch.setattr(v4_complete, "record", lambda *a, **k: False)
    r = saved(agent_cls(), question="Q?", contact="ada@example.com")
    assert {"change_step": "docs"} in r["action"]
    assert "Not saved" in r["response"] and "later" in r["response"]


def test_video_variant_has_avatar_audio_does_not(agent_cls):
    from experiences.workshop_staging.v4_complete import HybridCompleteVideoAgent
    assert "video_talking_file" in ai(render(HybridCompleteVideoAgent))["params"]
    assert "video_idle_file" in ai(render(HybridCompleteVideoAgent))["params"]
    assert "video_listening_file" in ai(render(HybridCompleteVideoAgent))["params"]
    assert "video_talking_file" not in ai(render(agent_cls))["params"]


def test_no_swml_in_file():
    assert "SWML" not in (pathlib.Path(__file__).parent.parent / "experiences/workshop_staging/v4_complete.py").read_text()
