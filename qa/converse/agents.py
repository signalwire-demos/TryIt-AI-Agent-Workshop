"""Resolve a scenario's agent key to a freshly built agent instance.

Registry demos use their ``EXPERIENCES`` key (``guacamole``); workshop step
agents use ``workshop-<slug>`` (``workshop-hello``), mirroring the
``/agents/workshop/<slug>`` routes app.py mounts them on.
"""
from __future__ import annotations

import os
import tempfile

# Agents that do not run a conversational ``ai`` verb the simulator can
# stand in for. The Sales Copilot renders ``ai_sidecar`` (a silent coach fed
# by a live call), not a talk-to-it agent.
UNSUPPORTED = {"sidecar": "renders ai_sidecar, not a conversational ai verb"}

_SANDBOX: str | None = None


def ensure_sandbox_env() -> str:
    """Point every agent's local SQLite file at a temp dir, like
    tests/conftest.py does, so a QA run never writes .db files into the repo
    and never sees real SignalWire credentials."""
    global _SANDBOX
    if _SANDBOX is None:
        _SANDBOX = tempfile.mkdtemp(prefix="qa-converse-")
    for var, name in (("UTILITY_DB_PATH", "volt_electric.db"),
                      ("UTILITY_STATE_DB_PATH", "volt_state.db"),
                      ("CABBY_DB_PATH", "cabby.db"),
                      ("HOUSECALL_DB_PATH", "housecall.db"),
                      ("PENNY_DB_PATH", "penny.db")):
        os.environ.setdefault(var, os.path.join(_SANDBOX, name))
    for var in ("SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_PROJECT_ID",
                "SIGNALWIRE_TOKEN"):
        os.environ.pop(var, None)
    return _SANDBOX


def _registry():
    from experiences.registry import EXPERIENCES
    return EXPERIENCES


def _workshop():
    from experiences.workshop_staging import STAGING_AGENTS
    from experiences.workshop_steps import WORKSHOP_AGENTS
    # The staging hybrid versions (/staging) are workshop-staging-hello etc.
    return {f"workshop-{slug}": cls for slug, cls in list(WORKSHOP_AGENTS) + list(STAGING_AGENTS)}


def live_agent_keys() -> list[str]:
    """Every non-hidden registry agent the simulator supports, then the
    workshop step agents."""
    keys = [e["key"] for e in _registry()
            if e.get("agent_factory") and not e.get("hidden")
            and e["key"] not in UNSUPPORTED]
    return keys + list(_workshop())


def all_agent_keys() -> list[str]:
    """Every resolvable key, hidden registry agents included."""
    return ([e["key"] for e in _registry() if e.get("agent_factory")]
            + list(_workshop()))


def build_agent(key: str):
    ensure_sandbox_env()
    if key in UNSUPPORTED:
        raise ValueError(f"agent {key!r} is not supported: {UNSUPPORTED[key]}")
    workshop = _workshop()
    if key in workshop:
        slug = key.split("-", 1)[1]
        return workshop[key](route=f"/agents/workshop/{slug}")
    for entry in _registry():
        if entry["key"] == key and entry.get("agent_factory"):
            return entry["agent_factory"]()
    raise KeyError(f"unknown agent {key!r}; known: {', '.join(all_agent_keys())}")
