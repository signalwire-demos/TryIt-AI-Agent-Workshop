"""extract_state_flow must keep the detail the chart needs, not just step names.

The post-prompt payload carries far more than the old extraction kept. Verified
against real captured call logs (postpromptviewer's call.json / new_call.json,
which are the same platform payload we receive):

  system-log action   metadata we were throwing away
  ------------------  ----------------------------------------------------------
  function_call       duration_ms
  gather_start        output_key, total_questions
  gather_question     key, question_index, question_type, requires_confirm
  gather_answer       key, attempt, confirmed
  gather_complete     answered, completion_action, output_key
  session_end         ended_by, reason
  attention_timeout   timeout_ms
  summarize_start     function, model
  session_start       model

and from the conversation entries, not system-log at all:

  assistant.tool_calls[].function.arguments   the real argument values
  tool.content                                the result the function returned

The old version kept from_step/to_step/trigger and a bare function name, which
is why the chart could only draw named boxes. The gather fields are what turn
into "Q: trip_type / A: round_trip" and the arguments are what turn into
"resolve_location / Atlanta, Georgia".

The fixture below is SYNTHETIC on purpose. The real sample logs contain a
patient's date of birth and phone numbers, and none of that belongs in this
repo just to test a parser.
"""
import pytest

from workshop.normalize import extract_state_flow


def _log():
    """A call_log shaped exactly like the platform's, covering every branch."""
    return {"call_log": [
        {"role": "system-log", "action": "session_start", "timestamp": 1,
         "metadata": {"step": "greeting", "step_index": 0, "model": "gpt-4o-mini",
                      "context": "default"}},

        # AI-chosen transition
        {"role": "system-log", "action": "step_change", "timestamp": 2,
         "metadata": {"from_step": "greeting", "from_index": 0,
                      "to_step": "get_destination", "to_index": 1,
                      "trigger": "ai_function", "context": "default"}},

        # The model asks for a tool, with real argument values...
        {"role": "assistant", "timestamp": 3, "tool_calls": [
            {"function": {"name": "resolve_location",
                          "arguments": '{"query":"Atlanta","field":"destination"}'}}]},
        # ...the tool answers...
        {"role": "tool", "timestamp": 4, "function_name": "resolve_location",
         "content": "Atlanta, Georgia (Hartsfield-Jackson)", "function_latency": 142},
        # ...and the platform logs the call itself.
        {"role": "system-log", "action": "function_call", "timestamp": 5,
         "metadata": {"function": "resolve_location", "native": False,
                      "step": "get_destination", "step_index": 1,
                      "duration_ms": 142, "context": "default"}},

        # A gather: one group, two questions, one of them confirmed.
        {"role": "system-log", "action": "gather_start", "timestamp": 6,
         "metadata": {"step": "collect_trip", "step_index": 2,
                      "output_key": "trip_answers", "total_questions": 2}},
        {"role": "system-log", "action": "gather_question", "timestamp": 7,
         "metadata": {"step": "collect_trip", "key": "trip_type",
                      "question_index": 0, "question_type": "string",
                      "requires_confirm": True}},
        {"role": "system-log", "action": "gather_answer", "timestamp": 8,
         "metadata": {"step": "collect_trip", "key": "trip_type",
                      "question_index": 0, "attempt": 0, "confirmed": True}},
        {"role": "system-log", "action": "gather_question", "timestamp": 9,
         "metadata": {"step": "collect_trip", "key": "adults",
                      "question_index": 1, "question_type": "integer",
                      "requires_confirm": False}},
        {"role": "system-log", "action": "gather_answer", "timestamp": 10,
         "metadata": {"step": "collect_trip", "key": "adults",
                      "question_index": 1, "attempt": 1, "confirmed": False}},
        {"role": "system-log", "action": "gather_complete", "timestamp": 11,
         "metadata": {"step": "collect_trip", "output_key": "trip_answers",
                      "answered": 2, "completion_action": "next_step"}},

        # A forced transition (the function's response carried change_step)
        {"role": "system-log", "action": "step_change", "timestamp": 12,
         "metadata": {"from_step": "collect_trip", "to_step": "wrap_up",
                      "trigger": "webhook_action", "context": "default"}},

        {"role": "system-log", "action": "attention_timeout", "timestamp": 13,
         "metadata": {"step": "wrap_up", "timeout_ms": 15000}},
        {"role": "system-log", "action": "summarize_start", "timestamp": 14,
         "metadata": {"function": "summarize_conversation", "model": "gpt-4o-mini"}},
        {"role": "system-log", "action": "session_end", "timestamp": 15,
         "metadata": {"step": "wrap_up", "ended_by": "agent", "reason": "hangup"}},
    ]}


@pytest.fixture()
def flow():
    return extract_state_flow(_log())


# ---- what already worked and must keep working -------------------------------

def test_keeps_the_original_shape():
    """The JS renderer and routes/workshop_api.py both read these keys."""
    f = extract_state_flow(_log())
    assert f["initial_step"] == "greeting"
    assert len(f["transitions"]) == 2
    assert f["transitions"][0]["trigger"] == "ai_function"
    assert [c["function"] for c in f["function_calls"]] == ["resolve_location"]


def test_degrades_on_junk():
    for junk in (None, {}, {"call_log": None}, {"call_log": ["nope", 3]}):
        f = extract_state_flow(junk)
        assert f["transitions"] == [] and f["function_calls"] == []
        assert f["initial_step"] is None


# ---- the detail the chart needs ---------------------------------------------

def test_function_calls_carry_duration_arguments_and_result(flow):
    fc = flow["function_calls"][0]
    assert fc["duration_ms"] == 142
    assert fc["arguments"] == {"query": "Atlanta", "field": "destination"}
    assert "Atlanta, Georgia" in fc["result"]


def test_gathers_are_grouped_with_their_questions_and_answers(flow):
    assert len(flow["gathers"]) == 1
    g = flow["gathers"][0]
    assert g["step"] == "collect_trip"
    assert g["output_key"] == "trip_answers"
    assert g["answered"] == 2
    assert g["completion_action"] == "next_step"
    assert [q["key"] for q in g["questions"]] == ["trip_type", "adults"]
    assert g["questions"][0]["confirmed"] is True
    assert g["questions"][0]["question_type"] == "string"
    assert g["questions"][1]["attempt"] == 1


def test_terminal_and_model_are_captured(flow):
    assert flow["session_end"]["ended_by"] == "agent"
    assert flow["session_end"]["reason"] == "hangup"
    assert flow["model"] == "gpt-4o-mini"
    assert flow["summarize"]["function"] == "summarize_conversation"
    assert flow["attention_timeouts"] == [{"step": "wrap_up", "timeout_ms": 15000}]


def test_stats_for_the_tile_row(flow):
    s = flow["stats"]
    assert s["transitions"] == 2
    # greeting, get_destination, collect_trip, wrap_up
    assert s["unique_steps"] == 4
    assert s["tool_calls"] == 1
    assert s["ai_initiated"] == 1       # one ai_function, one webhook_action
    assert s["forced"] == 1
    assert s["gather_questions"] == 2


def test_a_call_with_no_gathers_reports_an_empty_list():
    """Most workshop agents never gather, and that must not read as an error."""
    log = {"call_log": [e for e in _log()["call_log"]
                        if not str(e.get("action", "")).startswith("gather")]}
    f = extract_state_flow(log)
    assert f["gathers"] == []
    assert f["stats"]["gather_questions"] == 0


def test_arguments_that_are_not_json_do_not_explode():
    log = {"call_log": [
        {"role": "assistant", "tool_calls": [
            {"function": {"name": "f", "arguments": "not json {{{"}}]},
        {"role": "system-log", "action": "function_call",
         "metadata": {"function": "f", "step": "s"}},
    ]}
    fc = extract_state_flow(log)["function_calls"][0]
    assert fc["arguments"] is None or isinstance(fc["arguments"], (dict, str))


def test_repeated_calls_to_one_function_pair_in_order():
    """add_hints twice in a row must not both show the first call's args."""
    log = {"call_log": [
        {"role": "assistant", "tool_calls": [
            {"function": {"name": "add_hints", "arguments": '{"n":1}'}}]},
        {"role": "system-log", "action": "function_call",
         "metadata": {"function": "add_hints", "step": "s"}},
        {"role": "assistant", "tool_calls": [
            {"function": {"name": "add_hints", "arguments": '{"n":2}'}}]},
        {"role": "system-log", "action": "function_call",
         "metadata": {"function": "add_hints", "step": "s"}},
    ]}
    calls = extract_state_flow(log)["function_calls"]
    assert [c["arguments"]["n"] for c in calls] == [1, 2]
