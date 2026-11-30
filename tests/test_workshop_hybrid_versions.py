"""Hybrid workshop versions 1-3: hello, tools, then skills plus Sigmond's knowledge."""
import pathlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fixtures.fake_search import fake_search  # noqa: F401 (fixture)


def render(agent_cls):
    """Fetch the agent's SWML through its own router, with its own basic auth."""
    agent = agent_cls(route="/x")
    app = FastAPI()
    app.include_router(agent.as_router(), prefix="/x")
    r = TestClient(app).post("/x/", auth=agent.get_basic_auth_credentials(), json={})
    assert r.status_code == 200
    return r.json()


def ai(swml):
    return next(v["ai"] for v in swml["sections"]["main"] if "ai" in v)


def fns(swml):
    return [f["function"] for f in ai(swml).get("SWAIG", {}).get("functions", [])]


def test_v1_has_no_tools_and_hints(client):
    from experiences.workshop_staging.v1_hello import HybridHelloAgent
    swml = render(HybridHelloAgent)
    assert fns(swml) == []
    assert {"SignalWire", "Sigmond", "FreeSWITCH"} <= {h for h in ai(swml)["hints"] if isinstance(h, str)}


def test_v2_weather_and_facts(client):
    from experiences.workshop_staging.v2_tools import HybridToolsAgent
    swml = render(HybridToolsAgent)
    assert set(fns(swml)) == {"get_weather", "lookup_signalwire_fact"}
    assert {"SignalWire", "Sigmond", "FreeSWITCH"} <= {h for h in ai(swml)["hints"] if isinstance(h, str)}


def test_v2_fact_lookup_word_for_word(client):
    from experiences.workshop_staging.v2_tools import HybridToolsAgent, FACTS
    agent = HybridToolsAgent()
    assert agent.lookup_signalwire_fact({"topic": "Founder"}, {}).to_dict()["response"] == FACTS["founder"]
    assert "don't know" in agent.lookup_signalwire_fact({"topic": "x"}, {}).to_dict()["response"]


def test_no_swml_in_spoken_prompts():
    for f in ("v1_hello.py", "v2_tools.py", "v3_knowledge.py"):
        assert "SWML" not in pathlib.Path("experiences/workshop_staging", f).read_text()


V3_FNS = {"get_weather", "lookup_signalwire_fact", "get_current_time", "get_current_date",
          "calculate", "search_signalwire_knowledge"}


def test_v3_skills_and_knowledge(client, fake_search, monkeypatch):
    from experiences.workshop_staging.v3_knowledge import HybridKnowledgeAgent
    monkeypatch.setenv("SIGMOND_SEARCH_URL", "https://search.example")
    fake_search(results=[{"content": "SWAIG is tool calling.", "score": 0.9,
                          "metadata": {"filename": "glossary", "section": "SWAIG"}}])
    assert V3_FNS <= set(fns(render(HybridKnowledgeAgent)))
    agent = HybridKnowledgeAgent()
    fn = agent._tool_registry._swaig_functions["search_signalwire_knowledge"]
    out = str(fn.handler({"query": "swaig"}, {}).to_dict()["response"])
    assert "SWAIG is tool calling." in out


def test_v3_unhealthy_search_raises(client, fake_search, monkeypatch):
    from experiences.workshop_staging.v3_knowledge import HybridKnowledgeAgent
    monkeypatch.setenv("SIGMOND_SEARCH_URL", "https://search.example")
    fake_search(healthy=False)
    with pytest.raises(ValueError):
        HybridKnowledgeAgent()
