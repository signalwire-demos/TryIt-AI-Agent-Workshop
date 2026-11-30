"""Every showcase agent hears and understands "prompt and pray".

ASR can hear "prompt and pray" as "PrEP and PrEP", and an agent without the
guardrails then explains HIV medication. Every agent must carry the hints and
the context that prevent that.
"""
import json

import pytest

from experiences.registry import EXPERIENCES


def _live_factories():
    return [(e["key"], e["agent_factory"]) for e in EXPERIENCES
            if e.get("agent_factory")]


def _ai(swml: str) -> dict:
    doc = json.loads(swml)
    for section in doc["sections"]["main"]:
        if "ai" in section:
            return section["ai"]
    raise AssertionError("no ai verb")


def test_hello_step_hints_and_rewrites_prompt_and_pray():
    from experiences.workshop_steps.step04_hello import HelloAgent
    ai = _ai(HelloAgent()._render_swml())
    hints = ai["hints"]
    assert "prompt and pray" in hints
    rewrite = [h for h in hints if isinstance(h, dict)]
    assert any(h["replace"] == "prompt and pray" and h["ignore_case"]
               and "prep and prep" in h["pattern"] for h in rewrite)
    prompt = json.dumps(ai["prompt"])
    assert "Prompt and pray" in prompt
    assert "medical" in prompt


@pytest.mark.parametrize("key,factory", _live_factories())
def test_every_live_agent_gets_brand_hints_once(key, factory, tmp_path, monkeypatch):
    # Some factories seed SQLite files on first boot; keep them out of the repo.
    for var, name in (("UTILITY_DB_PATH", "volt_electric.db"),
                      ("UTILITY_STATE_DB_PATH", "volt_state.db"),
                      ("CABBY_DB_PATH", "cabby.db"),
                      ("HOUSECALL_DB_PATH", "housecall.db"),
                      ("PENNY_DB_PATH", "penny.db")):
        monkeypatch.setenv(var, str(tmp_path / name))
    agent = factory()
    hints = [h for h in agent._hints if h == "prompt and pray"]
    assert len(hints) == 1, key
    agent._render_swml()
    assert len([h for h in agent._hints if h == "prompt and pray"]) == 1, key
