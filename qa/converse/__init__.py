"""Automated conversational QA for the showcase's demo agents.

Three Claude roles talk through one scripted scenario:

* the agent simulator (``simulator.AgentSimulator``) stands in for the
  SignalWire platform's LLM: it renders the target agent's real SWML, rebuilds
  the system prompt (POM or contexts/steps), exposes the SWAIG functions as
  tools and runs every tool call through the agent's REAL handler;
* the caller (``caller.Caller``) plays the scenario's persona, optionally
  through a seeded ASR-noise filter (``asr``);
* the judge (``judge.Judge``) grades the transcript against the scenario's
  rubric plus the global rules and returns structured JSON.

``runner.run_scenario`` ties them together; ``scripts/qa_converse.py`` is the
CLI. See qa/converse/README.md for what this does and does not cover.
"""
