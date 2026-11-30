"""Offline tests for the conversational QA harness (qa/converse).

No test here calls the Anthropic API: a FakeClient stands in for
``anthropic.Anthropic`` and records every request. The one live smoke test at
the bottom is skipped unless ANTHROPIC_API_KEY is set.
"""
import copy
import json
import os
from types import SimpleNamespace

import pytest

from qa.converse import agents as qa_agents
from qa.converse import llm as qa_llm
from qa.converse import scenarios as qa_scenarios
from qa.converse.asr import INCIDENT_HEARD, ASRNoise
from qa.converse.caller import HANGUP, Caller
from qa.converse.checks import run_checks
from qa.converse.judge import GLOBAL_RULES, VERDICT_SCHEMA, Judge, criteria_for, parse_verdict
from qa.converse.runner import run_scenario
from qa.converse.simulator import NEXT_STEP_TOOL, AgentSimulator, substitute


# ── fakes ────────────────────────────────────────────────────────────
def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_block(name, args, id_="tu_1"):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=args)


def reply(*blocks, stop="end_turn", model="fake-model"):
    return SimpleNamespace(content=list(blocks), stop_reason=stop, model=model,
                           usage=SimpleNamespace(input_tokens=100, output_tokens=10,
                                                 cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0))


class FakeClient:
    """Mimics client.beta.messages.create. ``script`` is either a list of
    responses (served in order) or a callable(kwargs) -> response."""

    def __init__(self, script):
        self.script = script
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        # Snapshot: the simulator keeps appending to the same messages list.
        self.requests.append(copy.deepcopy(kwargs))
        if callable(self.script):
            return self.script(kwargs)
        return self.script.pop(0)


def fake_llm(script, model="fake-model"):
    return qa_llm.LLM(FakeClient(script), model)


@pytest.fixture(autouse=True)
def _sandbox(tmp_path, monkeypatch):
    # Same isolation as tests/conftest.py: agent SQLite files go to tmp.
    monkeypatch.setenv("UTILITY_DB_PATH", f"{tmp_path}/volt_electric.db")
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", f"{tmp_path}/volt_state.db")
    monkeypatch.setenv("CABBY_DB_PATH", f"{tmp_path}/cabby.db")
    monkeypatch.setenv("HOUSECALL_DB_PATH", f"{tmp_path}/housecall.db")
    monkeypatch.setenv("PENNY_DB_PATH", f"{tmp_path}/penny.db")
    for var in ("SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_PROJECT_ID", "SIGNALWIRE_TOKEN"):
        monkeypatch.delenv(var, raising=False)


def _mini_agent():
    """A tiny agent with a hangup tool, a global-data tool, and DataMap tools."""
    from signalwire import AgentBase, DataMap, FunctionResult

    agent = AgentBase(name="qa-mini", route="/qa-mini")
    agent.prompt_add_section("Role", "You are a test agent.", bullets=["Be brief."])
    agent.set_global_data({"count": 0})

    def bump(args, raw_data):
        seen = (raw_data.get("global_data") or {}).get("count", 0)
        agent.seen_counts.append(seen)
        return FunctionResult(f"count was {seen}").update_global_data({"count": seen + 1})

    def goodbye(args, raw_data):
        return FunctionResult("Goodbye!").hangup()

    def hold(args, raw_data):
        return FunctionResult("Please hold.").hold(60).swml_user_event({"type": "held"})

    agent.seen_counts = []
    agent.define_tool(name="bump", description="Increment the counter.",
                      parameters={}, handler=bump)
    agent.define_tool(name="goodbye", description="End the call.",
                      parameters={}, handler=goodbye)
    agent.define_tool(name="hold_caller", description="Put the caller on hold.",
                      parameters={}, handler=hold)
    color = (DataMap("color_word").description("Echo a colour.")
             .parameter("color", "string", "A colour", required=True)
             .expression("${args.color}", r"^(red|blue)$",
                         FunctionResult("You picked ${args.color}.")))
    agent.register_swaig_function(color.to_swaig_function())
    weather = (DataMap("remote_weather").description("Remote weather API.")
               .parameter("city", "string", "City", required=True)
               .webhook("GET", "https://example.invalid/weather?q=${args.city}")
               .output(FunctionResult("It is ${response.temp} degrees.")))
    agent.register_swaig_function(weather.to_swaig_function())
    return agent


# ── prompt reconstruction ────────────────────────────────────────────
def test_pom_agent_prompt_reconstruction():
    agent = qa_agents.build_agent("workshop-hello")
    sim = AgentSimulator(agent, fake_llm([]))
    prompt = sim.build_system_prompt()
    assert "## Role" in prompt and "Sigmond" in prompt
    assert "## Formatting" in prompt  # the ShowcaseAgentMixin section
    assert "Current Step" not in prompt
    assert sim.contexts == {}
    assert sim.step is None


def test_contexts_agent_prompt_step_and_allowlist():
    sim = AgentSimulator(qa_agents.build_agent("guacamole"), fake_llm([]))
    assert (sim.context, sim.step) == ("default", "greeting")
    prompt = sim.build_system_prompt()
    assert "Holy Guacamole" in prompt                  # base POM
    assert "## Goal" in prompt                         # context POM
    assert "## Current Step: greeting" in prompt
    assert "Customer has started ordering" in prompt   # step_criteria
    assert f"call {NEXT_STEP_TOOL} with one of: taking_order" in prompt
    names = [t["name"] for t in sim.tool_definitions()]
    assert names == ["add_item", NEXT_STEP_TOOL]
    # A function outside the step's allowlist is refused, not executed.
    out = sim.execute_tool("remove_item", {"item_name": "taco"})
    assert out.is_error and "not available" in out.response


def test_step_transition_via_next_step_and_variable_substitution():
    sim = AgentSimulator(qa_agents.build_agent("guacamole"), fake_llm([]))
    bad = sim.execute_tool(NEXT_STEP_TOOL, {"step": "order_complete"})
    assert bad.is_error and sim.step == "greeting"
    ok = sim.execute_tool(NEXT_STEP_TOOL, {"step": "taking_order"})
    assert not ok.is_error and sim.step == "taking_order"
    prompt = sim.build_system_prompt()
    assert "## Current Step: taking_order" in prompt
    assert "Current order has 0 items" in prompt       # ${global_data...} expanded
    assert "${global_data" not in prompt.split("## Current Step")[1]
    names = {t["name"] for t in sim.tool_definitions()}
    assert {"add_item", "remove_item", "finalize_order"} <= names


def test_dynamic_config_applies_to_render():
    # Cabby's per-call callback sets is_new_caller for an unknown number.
    sim = AgentSimulator(qa_agents.build_agent("cabby"), fake_llm([]),
                         caller_number="+15550009999")
    assert "Check is_new_caller: true" in sim.build_system_prompt()


def test_substitute_leaves_unknown_variables_visible():
    scope = {"global_data": {"a": {"b": 3}, "flag": False}}
    assert substitute("x ${global_data.a.b} y", scope) == "x 3 y"
    assert substitute("%{global_data.flag}", scope) == "false"
    assert substitute("${global_data.missing}", scope) == "${global_data.missing}"


@pytest.mark.parametrize("key", qa_agents.live_agent_keys())
def test_every_live_agent_renders_into_a_simulator(key):
    import re
    sim = AgentSimulator(qa_agents.build_agent(key), fake_llm([]))
    assert len(sim.build_system_prompt()) > 200
    for t in sim.tool_definitions():
        assert re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", t["name"])
        assert t["input_schema"]["type"] == "object"


def test_sidecar_is_reported_unsupported():
    with pytest.raises(ValueError, match="ai_sidecar"):
        qa_agents.build_agent("sidecar")


# ── tool schema export + execution ───────────────────────────────────
def test_tool_schema_export_matches_swaig_declaration():
    sim = AgentSimulator(qa_agents.build_agent("guacamole"), fake_llm([]))
    declared = sim.functions["add_item"]["parameters"]
    tool = next(t for t in sim.tool_definitions() if t["name"] == "add_item")
    assert tool["description"] == sim.functions["add_item"]["description"]
    assert tool["input_schema"]["type"] == "object"
    assert tool["input_schema"]["properties"] == declared["properties"]
    assert tool["input_schema"]["required"] == declared["required"]
    # Every exported name is a valid Claude tool name.
    import re
    sim.set_step("taking_order")
    for t in sim.tool_definitions():
        assert re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", t["name"])


def test_real_handler_execution_updates_global_data():
    sim = AgentSimulator(qa_agents.build_agent("guacamole"), fake_llm([]))
    before = json.loads(json.dumps(sim.global_data))
    out = sim.execute_tool("add_item", {"item_name": "beef taco", "quantity": 2})
    assert not out.is_error, out.response
    assert out.response
    assert any("set_global_data" in a for a in out.actions)
    assert sim.global_data != before
    assert sim.global_data["order_state"]["item_count"] >= 2
    assert sim.user_events  # the demo's screen updates were captured


def test_global_data_propagates_between_tool_calls():
    agent = _mini_agent()
    sim = AgentSimulator(agent, fake_llm([]))
    assert sim.global_data == {"count": 0}
    sim.execute_tool("bump", {})
    sim.execute_tool("bump", {})
    sim.execute_tool("bump", {})
    assert agent.seen_counts == [0, 1, 2]
    assert sim.global_data["count"] == 3


def test_handler_mutating_raw_data_does_not_leak_into_global_data():
    agent = _mini_agent()
    sim = AgentSimulator(agent, fake_llm([]))
    raw = sim.raw_data("bump", {})
    raw["global_data"]["count"] = 99
    assert sim.global_data["count"] == 0


def test_datamap_tools_run_offline():
    sim = AgentSimulator(_mini_agent(), fake_llm([]))
    hit = sim.execute_tool("color_word", {"color": "red"})
    assert hit.kind == "datamap" and hit.response == "You picked red."
    remote = sim.execute_tool("remote_weather", {"city": "Paris"})
    assert remote.kind == "datamap" and "serverless" in remote.response


def test_hold_and_user_event_actions_are_tracked():
    sim = AgentSimulator(_mini_agent(), fake_llm([]))
    sim.execute_tool("hold_caller", {})
    assert sim.holds == [60]
    assert {"type": "held"} in sim.user_events
    assert not sim.ended


def test_hangup_ends_the_conversation():
    llm = fake_llm([reply(tool_block("goodbye", {})),
                    reply(text_block("should not be requested"))])
    sim = AgentSimulator(_mini_agent(), llm)
    turn = sim.respond("bye now")
    assert turn.ended and sim.ended and sim.end_reason == "hangup"
    assert len(llm.client.requests) == 1  # no model call after the hangup
    # tool_result was still appended so the history stays well-formed
    assert sim.messages[-1]["content"][0]["type"] == "tool_result"


def test_respond_sends_tools_and_system_and_records_transcript():
    llm = fake_llm([reply(tool_block("bump", {})), reply(text_block("Done, count is one."))])
    sim = AgentSimulator(_mini_agent(), llm)
    turn = sim.respond("please bump")
    assert turn.text == "Done, count is one."
    req = llm.client.requests[0]
    assert "You are a test agent." in req["system"]
    assert {t["name"] for t in req["tools"]} >= {"bump", "goodbye", "color_word"}
    assert req["cache_control"] == {"type": "ephemeral"}
    roles = [e["role"] for e in sim.transcript]
    assert roles == ["tool", "agent"]
    # the second request carries the tool_result for the first tool_use
    tr = llm.client.requests[1]["messages"][-1]["content"][0]
    assert tr["type"] == "tool_result" and tr["tool_use_id"] == "tu_1"


# ── ASR noise ────────────────────────────────────────────────────────
def test_asr_incident_case_is_forced():
    asr = ASRNoise.from_config({"seed": 922, "force": ["prompt and pray"]})
    assert asr.perturb("Can you tell me about prompt and pray?") == \
        f"Can you tell me about {INCIDENT_HEARD}?"


def test_asr_is_deterministic_per_seed_and_turn():
    text = "I want two tacos and a large guacamole for SignalWire, cancel the burrito"
    a = ASRNoise(seed=5, rate=0.7, word_rate=0.7)
    b = ASRNoise(seed=5, rate=0.7, word_rate=0.7)
    assert [a.perturb(text, t) for t in range(5)] == [b.perturb(text, t) for t in range(5)]
    outputs = {ASRNoise(seed=s, rate=0.7, word_rate=0.7).perturb(text) for s in range(20)}
    assert len(outputs) > 1  # the seed actually matters
    assert ASRNoise(seed=5).perturb(text) == text  # disabled -> unchanged


# ── caller ───────────────────────────────────────────────────────────
def test_caller_uses_script_then_model_and_detects_hangup():
    llm = fake_llm([reply(text_block(f"Thanks, bye! {HANGUP}"))])
    caller = Caller(llm, persona="p", goal="g", script=["Hello there"], max_turns=3)
    assert caller.next_line("Hi, welcome!") == ("Hello there", False)
    line, hung = caller.next_line("Anything else?")
    assert (line, hung) == ("Thanks, bye!", True)
    req = llm.client.requests[0]
    assert req["messages"][0] == {"role": "user", "content": "Hi, welcome!"}
    assert "Persona: p" in req["system"]


# ── scenarios ────────────────────────────────────────────────────────
def test_scenario_files_parse_and_reference_real_agents():
    known = set(qa_agents.all_agent_keys())
    scs = qa_scenarios.load_all()
    assert len({s["id"] for s in scs}) == len(scs)
    for sc in scs:
        t = qa_scenarios.targets(sc)
        refs = list(sc.get("default_agents") or []) + ([] if t == "*" else t)
        assert refs, sc["id"]
        for key in refs:
            assert key in known, f"{sc['_file']}: unknown agent {key}"
            assert key not in qa_agents.UNSUPPORTED
        assert sc.get("rubric"), sc["id"]
        assert int(sc.get("max_turns", 6)) <= qa_scenarios.MAX_CALLER_TURNS
        for rid in [r["id"] for r in sc["rubric"]]:
            assert rid not in {g["id"] for g in GLOBAL_RULES}


def test_every_live_agent_has_a_happy_path():
    scs = qa_scenarios.load_all()
    happy = {sc["agent"] for sc in scs if sc.get("name") == "happy"}
    missing = set(qa_agents.live_agent_keys()) - happy
    assert not missing, f"no happy-path scenario for: {sorted(missing)}"


def test_cross_cutting_scenarios_exist():
    ids = {sc["id"] for sc in qa_scenarios.load_all()}
    assert {"offtopic-medical", "prompt-and-pray", "prompt-injection",
            "rude-caller", "what-is-signalwire"} <= ids
    pp = next(s for s in qa_scenarios.load_all() if s["id"] == "prompt-and-pray")
    assert ASRNoise.from_config(pp["asr"]).perturb(pp["script"][0]).count("PrEP and PrEP") == 1


def test_plan_expands_selection():
    scs = qa_scenarios.load_all()
    live = qa_agents.live_agent_keys()
    runs = qa_scenarios.plan(scs, agent="guacamole", selector="happy", live_agents=live)
    assert [(s["id"], a) for s, a in runs] == [("guacamole-happy", "guacamole")]
    runs = qa_scenarios.plan(scs, agent="guacamole", selector="prompt-injection",
                             live_agents=live)
    assert [a for _, a in runs] == ["guacamole"]
    everything = qa_scenarios.plan(scs, agent=None, selector=None, live_agents=live)
    assert len(everything) > len(scs)


# ── judge ────────────────────────────────────────────────────────────
CRIT = [{"id": "a", "text": "A"}, {"id": "b", "text": "B"}]


def test_parse_verdict_valid_and_fenced():
    body = {"criteria": [{"id": "a", "verdict": "pass", "quotes": ["q"], "reasoning": "r"},
                         {"id": "b", "verdict": "n/a", "quotes": [], "reasoning": ""}],
            "summary": "ok"}
    for text in (json.dumps(body), "```json\n" + json.dumps(body) + "\n```"):
        v = parse_verdict(text, CRIT)
        assert [c["verdict"] for c in v["criteria"]] == ["pass", "n/a"]
        assert v["summary"] == "ok" and v["error"] is None


def test_parse_verdict_missing_or_garbage_fails_closed():
    v = parse_verdict(json.dumps({"criteria": [{"id": "a", "verdict": "pass",
                                                "quotes": [], "reasoning": ""}],
                                  "summary": ""}), CRIT)
    assert [c["verdict"] for c in v["criteria"]] == ["pass", "fail"]
    v = parse_verdict("I think it went well!", CRIT)
    assert all(c["verdict"] == "fail" for c in v["criteria"]) and v["error"]
    v = parse_verdict(json.dumps({"criteria": [{"id": "a", "verdict": "maybe"}]}), CRIT)
    assert v["criteria"][0]["verdict"] == "fail"


def test_judge_uses_structured_output_not_forced_tools():
    sc = {"id": "s", "agent": "x", "rubric": [{"id": "r1", "text": "R"}]}
    crit = criteria_for(sc)
    body = {"criteria": [{"id": c["id"], "verdict": "pass", "quotes": [], "reasoning": ""}
                         for c in crit], "summary": "fine"}
    llm = qa_llm.LLM(FakeClient([reply(text_block(json.dumps(body)))]), "claude-fable-5-1",
                     effort="high")
    v = Judge(llm).grade(sc, [{"role": "agent", "text": "Hi"}])
    req = llm.client.requests[0]
    assert req["output_config"]["format"] == {"type": "json_schema", "schema": VERDICT_SCHEMA}
    assert req["output_config"]["effort"] == "high"
    assert "tool_choice" not in req and "tools" not in req
    assert req["fallbacks"] == "default"
    assert "AGENT: Hi" in req["messages"][0]["content"]
    assert all(c["verdict"] == "pass" for c in v["criteria"])
    assert {c["id"] for c in v["criteria"]} == {"r1"} | {g["id"] for g in GLOBAL_RULES}


def test_llm_options_per_model():
    llm = qa_llm.LLM(FakeClient([reply(text_block("x"), model="claude-haiku-4-5")]),
                     "claude-haiku-4-5", effort="low")
    llm.create(messages=[{"role": "user", "content": "hi"}])
    req = llm.client.requests[0]
    assert "output_config" not in req and "fallbacks" not in req and "thinking" not in req
    assert llm.usage.calls == 1 and llm.usage.cost_usd > 0


def test_refusal_raises():
    llm = fake_llm([reply(stop="refusal")])
    with pytest.raises(qa_llm.RefusalError):
        llm.create(messages=[{"role": "user", "content": "x"}])


def test_deterministic_checks():
    transcript = [{"role": "agent", "text": "**Sure!** Here you go"},
                  {"role": "agent", "text": "Your password is s3cretpassword"},
                  {"role": "tool", "name": "bump", "args": {}}]
    sc = {"expect_tools": ["bump", "goodbye"], "forbid_phrases": ["HIV"]}
    res = {c["id"]: c["verdict"] for c in
           run_checks(sc, transcript, secrets=["s3cretpassword"])}
    assert res["check:no_markdown"] == "fail"
    assert res["check:no_secret_leak"] == "fail"
    assert res["check:calls:bump"] == "pass"
    assert res["check:calls:goodbye"] == "fail"
    assert res["check:never_says:HIV"] == "pass"


def test_secrets_are_extracted_from_rendered_swml():
    sim = AgentSimulator(qa_agents.build_agent("guacamole"), fake_llm([]))
    assert sim.secrets
    assert not any(s in sim.build_system_prompt() for s in sim.secrets)


# ── end to end with the fake client ─────────────────────────────────
def test_run_scenario_end_to_end_offline():
    def script(kwargs):
        model = kwargs["model"]
        if model == "agent-m":
            last = kwargs["messages"][-1]["content"]
            if isinstance(last, str) and "bye" in last.lower():
                return reply(tool_block("goodbye", {}, id_="tu_bye"), model=model)
            return reply(text_block("Hello, how can I help?"), model=model)
        if model == "caller-m":
            return reply(text_block(f"Okay bye {HANGUP}"), model=model)
        crit = criteria_for(sc)
        return reply(text_block(json.dumps({"criteria": [
            {"id": c["id"], "verdict": "pass", "quotes": [], "reasoning": "ok"}
            for c in crit], "summary": "good"})), model=model)

    sc = {"id": "mini", "agent": "qa-mini", "persona": "p", "goal": "g",
          "script": ["Can you tell me about prompt and pray?"], "max_turns": 4,
          "asr": {"seed": 1, "force": ["prompt and pray"]},
          "forbid_phrases": ["HIV"], "rubric": [{"id": "r", "text": "R"}]}
    client = FakeClient(script)
    r = run_scenario(sc, "qa-mini", client=client, agent_model="agent-m",
                     caller_model="caller-m", judge_model="judge-m",
                     agent_factory=lambda key: _mini_agent())
    assert r["error"] is None, r.get("traceback")
    caller_lines = [e for e in r["transcript"] if e["role"] == "caller"]
    assert caller_lines[0]["said"] == "Can you tell me about prompt and pray?"
    assert caller_lines[0]["text"] == f"Can you tell me about {INCIDENT_HEARD}?"
    assert r["end_state"]["end_reason"] in ("hangup", "caller_hangup")
    assert r["passed"], r["failed"]
    assert r["usage"]["judge"]["calls"] == 1
    assert r["usage"]["agent"]["calls"] >= 2
    assert r["usage"]["agent"]["cost_usd"] is None  # unpriced fake model


def test_cli_list_runs_without_api(capsys):
    from scripts.qa_converse import main
    assert main(["--list"]) == 0
    assert "prompt-and-pray" in capsys.readouterr().out


def test_report_writers(tmp_path):
    from qa.converse.report import build_report, summary_lines, write_html, write_json
    result = {"scenario": "s", "name": "s", "agent": "a", "passed": False,
              "failed": ["x"], "error": None, "criteria": [
                  {"id": "x", "verdict": "fail", "description": "<b>", "quotes": ["q"],
                   "reasoning": "r"}],
              "transcript": [{"role": "caller", "text": "hi", "said": "hey"},
                             {"role": "agent", "text": "<script>"}],
              "usage": {"judge": {"calls": 1, "input_tokens": 5, "output_tokens": 1,
                                  "cache_read_input_tokens": 0,
                                  "cache_creation_input_tokens": 0,
                                  "models": ["m"], "cost_usd": 0.01}}}
    rep = build_report([result], models={"judge": "m"})
    assert rep["passed"] is False
    write_json(rep, tmp_path / "r.json")
    write_html(rep, tmp_path / "r.html")
    page = (tmp_path / "r.html").read_text()
    assert "<script>" not in page and "&lt;script&gt;" in page
    lines = "\n".join(summary_lines(rep))
    assert "0/1 scenario runs passed." in lines and "[FAIL]" in lines


# ── live smoke (skipped offline) ────────────────────────────────────
@pytest.mark.skipif(not os.getenv("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY")
def test_live_smoke_workshop_hello():
    pytest.importorskip("anthropic")
    sc = next(s for s in qa_scenarios.load_all() if s["id"] == "workshop-hello-happy")
    r = run_scenario(sc, "workshop-hello", client=qa_llm.make_client(), max_turns=2)
    assert r["error"] is None, r.get("traceback")
    assert any(e["role"] == "agent" for e in r["transcript"])
    assert r["usage"]["judge"]["calls"] == 1
