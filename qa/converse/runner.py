"""Run one scenario end to end: agent <-> caller conversation, then grading."""
from __future__ import annotations

import time
import traceback

from . import llm as llm_mod
from .agents import build_agent
from .asr import ASRNoise
from .caller import Caller
from .checks import run_checks
from .judge import Judge
from .scenarios import MAX_CALLER_TURNS
from .simulator import AgentSimulator


def run_scenario(scenario: dict, agent_key: str, *, client,
                 agent_model: str | None = None, caller_model: str | None = None,
                 judge_model: str | None = None, max_turns: int | None = None,
                 asr_seed: int | None = None, judge: bool = True,
                 agent_factory=None) -> dict:
    started = time.time()
    agent_llm = llm_mod.LLM(client, agent_model or llm_mod.agent_model(),
                            effort="low", max_tokens=2048)
    caller_llm = llm_mod.LLM(client, caller_model or llm_mod.caller_model(),
                             max_tokens=300)
    judge_llm = llm_mod.LLM(client, judge_model or llm_mod.judge_model(),
                            effort="high", max_tokens=16000)
    # A CLI --max-turns overrides the scenario; otherwise scenarios are capped
    # at MAX_CALLER_TURNS to keep a full run cheap.
    turns = max_turns if max_turns else min(
        int(scenario.get("max_turns") or MAX_CALLER_TURNS), MAX_CALLER_TURNS)
    result = {"scenario": scenario.get("id"), "name": scenario.get("name"),
              "agent": agent_key, "description": scenario.get("description", ""),
              "file": scenario.get("_file"), "transcript": [], "criteria": [],
              "error": None}
    sim = None
    try:
        agent = (agent_factory or build_agent)(agent_key)
        sim = AgentSimulator(agent, agent_llm,
                             request_data=scenario.get("request"),
                             query=scenario.get("query"),
                             caller_number=scenario.get("caller_number", "+15555550123"))
        caller = Caller(caller_llm, persona=scenario.get("persona", "A typical caller."),
                        goal=scenario.get("goal", "Try the demo."),
                        script=scenario.get("script"), max_turns=turns)
        asr = ASRNoise.from_config(scenario.get("asr"), seed=asr_seed)

        agent_turn = None
        if scenario.get("agent_speaks_first", True):
            agent_turn = sim.respond(None)
        for i in range(turns):
            if sim.ended:
                break
            said, hung_up = caller.next_line(agent_turn.text if agent_turn else "")
            if not said and hung_up:
                sim.transcript.append({"role": "system", "note": "caller hung up"})
                sim._end("caller_hangup")
                break
            heard = asr.perturb(said, turn=i)
            sim.record_caller(said, heard)
            agent_turn = sim.respond(heard)
            if hung_up:
                sim.transcript.append({"role": "system", "note": "caller hung up"})
                sim._end("caller_hangup")
                break
        if not sim.ended:
            sim._end("max_turns")
        result["transcript"] = sim.transcript
        result["end_state"] = sim.state()
        base_prompt = sim.last_system_prompt
        result["criteria"] = run_checks(scenario, sim.transcript,
                                        system_prompt=base_prompt, secrets=sim.secrets)
        if judge:
            verdict = Judge(judge_llm).grade(scenario, sim.transcript,
                                             agent_prompt=base_prompt,
                                             end_state=result["end_state"])
            result["criteria"] += verdict["criteria"]
            result["judge_summary"] = verdict["summary"]
            if verdict.get("error"):
                result["error"] = verdict["error"]
    except Exception as exc:  # one broken scenario must not sink the run
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()
        if sim is not None:
            result["transcript"] = sim.transcript
    result["usage"] = {"agent": agent_llm.usage.to_dict(),
                       "caller": caller_llm.usage.to_dict(),
                       "judge": judge_llm.usage.to_dict()}
    result["failed"] = [c["id"] for c in result["criteria"] if c["verdict"] == "fail"]
    result["passed"] = not result["failed"] and not result["error"]
    result["seconds"] = round(time.time() - started, 1)
    return result


def total_usage(results: list[dict]) -> dict:
    out: dict = {}
    for r in results:
        for role, u in (r.get("usage") or {}).items():
            agg = out.setdefault(role, {"calls": 0, "input_tokens": 0, "output_tokens": 0,
                                        "cache_read_input_tokens": 0,
                                        "cache_creation_input_tokens": 0,
                                        "cost_usd": 0.0, "models": set()})
            for k in ("calls", "input_tokens", "output_tokens",
                      "cache_read_input_tokens", "cache_creation_input_tokens"):
                agg[k] += u.get(k, 0)
            if u.get("cost_usd") is None:
                agg["cost_usd"] = None
            elif agg["cost_usd"] is not None:
                agg["cost_usd"] += u["cost_usd"]
            agg["models"] |= set(u.get("models") or [])
    for agg in out.values():
        agg["models"] = sorted(agg["models"])
        if agg["cost_usd"] is not None:
            agg["cost_usd"] = round(agg["cost_usd"], 4)
    return out
