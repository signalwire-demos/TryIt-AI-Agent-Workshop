"""Scenario catalog for live voice QA (qa/live/scenarios.json).

A scenario is data, never prompt code: persona, goal, lines to say, and
success criteria. The QA caller receives one per job_id; the admin QA API
resolves which one from a (target, scenario) pair.

Targets are validated against the registry here, not trusted from the
request: a target must be a live, visitor-dialable registry entry, which is
what guarantees the dial goes to a Call Fabric address and never the PSTN.
"""
import json
from functools import lru_cache
from pathlib import Path

from experiences import registry

SCENARIOS_PATH = Path(__file__).resolve().parents[2] / "qa" / "live" / "scenarios.json"
DEFAULT_MAX_TURNS = 8
MAX_TURNS_CEILING = 16


@lru_cache(maxsize=1)
def catalog() -> dict:
    return json.loads(SCENARIOS_PATH.read_text())


def skip_reason(target: str) -> str:
    """Why `target` is never QA-called, or '' when it can be."""
    reason = catalog().get("skipped", {}).get(target)
    if reason:
        return reason
    entry = registry.get(target)
    if entry and entry.get("provisionable") is False:
        return "Not dialable: this agent never answers a visitor leg."
    return ""


def dialable_targets() -> list[str]:
    """Registry keys a QA call may be placed to: live, backed by an agent,
    not hidden, and not flagged unprovisionable. Same filter the visitor
    token endpoint applies, so QA only ever reaches what a visitor could."""
    return [e["key"] for e in registry.EXPERIENCES
            if e.get("live") and e.get("agent_factory") and not e.get("hidden")
            and e.get("provisionable") is not False and e["key"] != "qa_caller"]


def _normalize(raw: dict, target: str) -> dict:
    defaults = catalog().get("defaults", {})
    try:
        turns = int(raw.get("max_turns") or defaults.get("max_turns") or DEFAULT_MAX_TURNS)
    except (TypeError, ValueError):
        turns = DEFAULT_MAX_TURNS
    entry = registry.get(target) or {}
    return {
        "id": raw["id"],
        "target": target,
        "target_title": entry.get("title", target),
        "persona": str(raw.get("persona", "")),
        "goal": str(raw.get("goal", "")),
        "say_this": [str(s) for s in raw.get("say_this", [])],
        "success_criteria": [str(s) for s in raw.get("success_criteria", [])],
        "max_turns": max(2, min(turns, MAX_TURNS_CEILING)),
    }


def resolve(target: str, scenario_id: str | None = None) -> dict | None:
    """The scenario for `target`. No id means the target's own scenario; a
    cross-cutting id applies that scenario to this target. None if unknown."""
    cat = catalog()
    for raw in cat.get("scenarios", []):
        if raw.get("target") != target:
            continue
        if scenario_id in (None, "", raw["id"]):
            return _normalize(raw, target)
    for raw in cat.get("cross_cutting", []):
        if scenario_id == raw["id"]:
            return _normalize(raw, target)
    return None


def suite_plan(targets: list[str] | None = None,
               include_cross_cutting: bool = True) -> list[dict]:
    """Every (target, scenario) pair a full suite runs, in a stable order.
    Skipped targets are listed with their reason so the report shows them."""
    cat = catalog()
    wanted = set(targets) if targets else None
    plan = []
    for raw in cat.get("scenarios", []):
        t = raw.get("target")
        if wanted is not None and t not in wanted:
            continue
        plan.append({"target": t, "scenario": raw["id"], "skip": skip_reason(t)})
    for t, reason in cat.get("skipped", {}).items():
        if wanted is None or t in wanted:
            plan.append({"target": t, "scenario": f"{t}_skipped", "skip": reason})
    if include_cross_cutting:
        for raw in cat.get("cross_cutting", []):
            for t in raw.get("targets", []):
                if wanted is not None and t not in wanted:
                    continue
                plan.append({"target": t, "scenario": raw["id"], "skip": skip_reason(t)})
    return plan
