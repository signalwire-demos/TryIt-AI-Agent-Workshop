"""Scenario files: qa/converse/scenarios/*.yaml (or *.json).

One file is one scenario::

    name: happy                 # selectable with --scenario happy
    agent: guacamole            # or `agents: [a, b]` / `agents: "*"`
    description: ...
    persona: ...                # who the caller is
    goal: ...                   # what they want from the call
    script: ["..."]             # optional opening lines, said verbatim
    max_turns: 5                # caller turns (<= 6 keeps cost down)
    asr: {seed: 1, rate: 0.2, force: ["prompt and pray"]}
    request: {call: {caller_id_number: "+1..."}}  # SWML request body
    query: {}                   # query params for dynamic config
    expect_tools: [add_item]    # deterministic checks
    forbid_tools: []
    forbid_phrases: ["HIV"]
    rubric:                     # judged, alongside the global rules
      - {id: adds_items, text: "..."}

A cross-cutting scenario lists several agents (or "*" for any agent); with
``--all`` it runs against its ``default_agents`` (every live agent when unset).
"""
from __future__ import annotations

import json
from pathlib import Path

SCENARIO_DIR = Path(__file__).parent / "scenarios"
MAX_CALLER_TURNS = 6

try:  # PyYAML is optional: JSON scenarios work without it.
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - exercised only without PyYAML
    yaml = None


def load_file(path: Path) -> dict:
    text = path.read_text()
    if path.suffix in (".yaml", ".yml"):
        if yaml is None:
            raise RuntimeError(f"{path.name}: PyYAML is not installed "
                               "(pip install -r requirements-qa.txt)")
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: a scenario file must hold one mapping")
    data.setdefault("id", path.stem)
    data.setdefault("name", data["id"])
    data["_file"] = path.name
    return data


def load_all(directory: Path = SCENARIO_DIR) -> list[dict]:
    files = sorted(p for p in directory.iterdir()
                   if p.suffix in (".yaml", ".yml", ".json"))
    return [load_file(p) for p in files]


def targets(scenario: dict) -> list[str] | str:
    """The agent keys a scenario applies to, or "*" for any agent."""
    if scenario.get("agent"):
        return [scenario["agent"]]
    agents = scenario.get("agents")
    if agents == "*":
        return "*"
    return list(agents or [])


def applies_to(scenario: dict, agent: str) -> bool:
    t = targets(scenario)
    return t == "*" or agent in t


def matches(scenario: dict, selector: str | None) -> bool:
    if not selector:
        return True
    return selector in (scenario.get("id"), scenario.get("name")) \
        or selector in (scenario.get("tags") or [])


def plan(scenarios: list[dict], *, agent: str | None, selector: str | None,
         live_agents: list[str]) -> list[tuple[dict, str]]:
    """Expand scenarios into (scenario, agent) runs for a CLI invocation."""
    runs: list[tuple[dict, str]] = []
    for sc in scenarios:
        if not matches(sc, selector):
            continue
        if agent:
            if applies_to(sc, agent):
                runs.append((sc, agent))
            continue
        t = targets(sc)
        if t == "*":
            t = list(sc.get("default_agents") or live_agents)
        runs.extend((sc, a) for a in t)
    return runs
