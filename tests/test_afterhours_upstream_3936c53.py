"""The upstream signalwire-demos/afterhours redesign (3936c53), ported.

- The CALLER decides what is an emergency: set_urgency refuses an
  unconfirmed emergency (gas is the exception).
- Triage banks issue_type / issue_description; the intake is gather_info and
  never asks for them again.
- confirm_request reads either store, keeps the fuller description, rejects
  a name-as-address or an address with no number, and folds spoken digits.
- enable_barge, a 30s attention timeout with a prompt, a static greeting,
  end_call and a post-AI hangup.
- request_submitted carries the ticket under "request", which is what the
  hosted dispatch board (web/apps/afterhours/app.js) reads.

Each test fails on the pre-port agent (the old seven set_* tool chain).
"""
import json
import pathlib

import pytest

from experiences.afterhours.agent import normalize_spoken_digits
from experiences.registry import get

APP_JS = (pathlib.Path(__file__).resolve().parent.parent
          / "web" / "apps" / "afterhours" / "app.js")


@pytest.fixture
def agent():
    return get("afterhours")["agent_factory"]()


def _call(agent, name, args=None, global_data=None):
    handler = agent._tool_registry.get_all_functions()[name].handler
    return handler(args or {}, {"global_data": global_data or {}}).to_dict()


def _actions(result, key):
    return [a[key] for a in result.get("action", []) if key in a]


def _ai(agent):
    swml = agent._render_swml()
    swml = json.loads(swml) if isinstance(swml, str) else swml
    main = swml["sections"]["main"]
    return swml, next(v["ai"] for v in main if "ai" in v)


def _app_event(result, etype):
    for swml in _actions(result, "SWML"):
        for verb in swml["sections"]["main"]:
            ev = (verb.get("user_event") or {}).get("event") or {}
            if ev.get("type") == etype:
                return ev
    return None


# --- tool surface ------------------------------------------------------------

def test_tool_set_is_the_triage_gather_design(agent):
    names = set(agent._tool_registry.get_all_functions())
    assert names == {"start_service_request", "set_urgency", "confirm_request",
                     "end_call", "cancel_flow"}
    assert get("afterhours")["tool_count"] == len(names)


def test_contexts_triage_then_two_gather_intakes(agent):
    _, ai = _ai(agent)
    ctx = ai["prompt"]["contexts"]
    assert list(ctx)[0] == "triage"
    assert {"triage", "emergency_intake", "service_request", "greeting"} <= set(ctx)
    for name, c in ctx.items():
        for step in c["steps"]:
            # An omitted list inherits the previous step's tools.
            assert "functions" in step, (name, step["name"])
    for name, keys in (("emergency_intake", ["customer_name", "service_address", "callback_primary"]),
                       ("service_request", ["customer_name", "service_address", "unit_info",
                                            "ownership", "callback_primary"])):
        gather = ctx[name]["steps"][0]["gather_info"]
        assert [q["key"] for q in gather["questions"]] == keys
        assert gather["output_key"] == "intake"
        assert gather["completion_action"] == "next_step"
        # issue_type is banked at triage, never re-asked.
        assert "issue_type" not in keys and "issue_description" not in keys
    assert ctx["greeting"]["steps"][0]["functions"] == ["start_service_request", "end_call", "cancel_flow"]


# --- set_urgency: the caller decides ------------------------------------------

def test_unconfirmed_emergency_is_refused(agent):
    r = _call(agent, "set_urgency", {"is_emergency": True, "confirmed_by_caller": False,
                                     "issue_description": "my air conditioner is not working"})
    assert "Ask the caller directly" in r["response"]
    assert not _actions(r, "change_context")
    assert not _actions(r, "set_global_data")


def test_gas_skips_the_question_and_gives_the_safety_line(agent):
    r = _call(agent, "set_urgency", {"is_emergency": True, "confirmed_by_caller": False,
                                     "gas_smell": True})
    assert _actions(r, "change_context") == ["emergency_intake"]
    assert "leave the building" in r["response"] and "nine one one" in r["response"]
    (gd,) = _actions(r, "set_global_data")
    assert gd["pending_request"]["gas_smell"] is True


def test_confirmed_routine_banks_what_the_caller_said(agent):
    r = _call(agent, "set_urgency", {"is_emergency": False, "confirmed_by_caller": True,
                                     "issue_type": "heating_repair",
                                     "issue_description": "furnace is banging"})
    assert _actions(r, "change_context") == ["service_request"]
    (gd,) = _actions(r, "set_global_data")
    assert gd["pending_request"] == {"is_emergency": False, "gas_smell": False,
                                     "issue_type": "heating_repair",
                                     "issue_description": "furnace is banging"}


# --- confirm_request ------------------------------------------------------------

def _gd(**intake):
    return {"intake": intake,
            "pending_request": {"is_emergency": True, "issue_type": "heating_repair",
                                "issue_description": "furnace isn't working"}}


def test_confirm_reads_both_stores_and_keeps_the_fuller_description(agent):
    gd = _gd(customer_name="Jim Smith", callback_primary="+15551234567",
             service_address="12 Oak Street, Pittsburgh one five two two two",
             issue_description="Not working")
    r = _call(agent, "confirm_request", global_data=gd)
    assert "missing" not in r["response"]
    (ticket,) = agent.service_requests.values()
    assert ticket["issue_description"] == "furnace isn't working"
    assert ticket["issue_type"] == "heating_repair" and ticket["is_emergency"] is True
    assert ticket["service_address"] == "12 Oak Street, Pittsburgh 15222"
    assert _actions(r, "change_context") == ["greeting"]
    (gd_out,) = _actions(r, "set_global_data")
    assert gd_out["intake"] == {} and gd_out["pending_request"] == {}


def test_request_submitted_event_matches_the_hosted_board(agent):
    gd = _gd(customer_name="Pat", service_address="742 Evergreen Terrace",
             callback_primary="+15551234567")
    r = _call(agent, "confirm_request", global_data=gd)
    ev = _app_event(r, "request_submitted")
    assert ev and ev["request"]["service_address"] == "742 Evergreen Terrace"
    # app.js dereferences eventData.request; the old port sent "ticket" and
    # the board threw before it could refresh.
    assert "eventData.request" in APP_JS.read_text()


@pytest.mark.parametrize("addr,why", [
    ("Jim Smith", "the name was recorded instead"),
    ("Oak Street, Pittsburgh", "no street number"),
])
def test_confirm_rejects_impossible_addresses(agent, addr, why):
    gd = _gd(customer_name="Jim Smith", service_address=addr, callback_primary="555 0100")
    r = _call(agent, "confirm_request", global_data=gd)
    assert why in r["response"]
    assert agent.service_requests == {}


def test_confirm_free_text_issue_type_is_normalised(agent):
    gd = {"intake": {"customer_name": "Ana", "service_address": "9 Elm St",
                     "callback_primary": "555", "issue_type": "the furnace"},
          "pending_request": {"issue_description": "no heat"}}
    _call(agent, "confirm_request", global_data=gd)
    (ticket,) = agent.service_requests.values()
    assert ticket["issue_type"] == "heating_repair" and ticket["is_emergency"] is False


@pytest.mark.parametrize("spoken,want", [
    ("Pittsburgh, Pennsylvania one five two two two", "Pittsburgh, Pennsylvania 15222"),
    ("Pittsburgh one five 222", "Pittsburgh 15222"),
    ("12 Seven Oaks Road", "12 Seven Oaks Road"),
    ("", ""),
])
def test_normalize_spoken_digits(spoken, want):
    assert normalize_spoken_digits(spoken) == want


# --- turn-taking and closing -----------------------------------------------------

def test_turn_taking_params_and_post_ai_hangup(agent):
    swml, ai = _ai(agent)
    p = ai["params"]
    assert p["enable_barge"] is True
    assert p["attention_timeout"] == 30000 and p["attention_timeout_prompt"]
    assert p["static_greeting"].startswith("Thank you for calling Wire Heating and Air")
    assert p["static_greeting_no_barge"] is False and p["wait_for_user"] is False
    verbs = [next(iter(v)) for v in swml["sections"]["main"]]
    assert verbs.index("hangup") > verbs.index("ai")


def test_end_call_hangs_up(agent):
    r = _call(agent, "end_call")
    assert {"hangup": True} in r["action"]


# --- what was deliberately NOT ported -------------------------------------------

def test_upstream_diagnostics_not_ported(agent):
    _, ai = _ai(agent)
    p = ai["params"]
    assert "swaig_post_conversation" not in p
    assert not any(k.startswith("ai_model") for k in p)
    # The voice picker IS ported now, per caller (tests/test_afterhours_voice.py):
    # with no pick the default is still adam, and the pick never rides the token.
    assert ai["languages"][0]["voice"] == "elevenlabs.adam"
    assert "/get_token" not in APP_JS.read_text()
