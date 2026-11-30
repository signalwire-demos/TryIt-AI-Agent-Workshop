"""Live tool source for the Tools drawer."""
import experiences.tool_source as ts


def test_returns_real_source_for_every_tool():
    tools = ts.tools_for("concierge")
    names = {t["name"] for t in tools}
    assert {"highlight_pillar", "transfer_to_demo"} <= names
    for t in tools:
        assert t["source"], f"{t['name']} has no source"
        assert t["description"]


def test_source_is_dedented():
    """Handlers are nested inside the agent's __init__, so raw source carries
    eight spaces of indent on every line -- pure waste in a narrow drawer."""
    tool = next(t for t in ts.tools_for("concierge") if t["name"] == "highlight_pillar")
    first = tool["source"].splitlines()[0]
    assert first == first.lstrip(), "leading indent was not stripped"


def test_def_line_points_at_the_handler_not_the_decorator():
    """The decorator spans several lines above the def. Highlighting line zero
    would land on @self.tool, not on the code that ran."""
    tool = next(t for t in ts.tools_for("concierge") if t["name"] == "highlight_pillar")
    lines = tool["source"].splitlines()
    assert lines[tool["def_line"]].lstrip().startswith("def highlight_pillar(")
    assert tool["def_line"] > 0


def test_unknown_experience_is_empty_not_an_error():
    assert ts.tools_for("no-such-experience") == []


def test_experience_without_an_agent_is_empty():
    # workshop is a UI shell in the registry, not an agent.
    assert ts.tools_for("postpromptviewer") == []


def test_results_are_cached(monkeypatch):
    ts.clear_cache()
    first = ts.tools_for("concierge")

    def explode():
        raise AssertionError("factory rebuilt an agent that should be cached")

    from experiences import registry
    entry = registry.get("concierge")
    monkeypatch.setitem(entry, "agent_factory", explode)
    assert ts.tools_for("concierge") is first


def test_api_serves_tools(client):
    body = client.get("/api/experiences/concierge/tools").json()
    assert body["key"] == "concierge"
    names = {t["name"] for t in body["tools"]}
    assert "transfer_to_demo" in names
    tool = next(t for t in body["tools"] if t["name"] == "transfer_to_demo")
    assert "def transfer_to_demo(" in tool["source"]


def test_api_unknown_experience_404s(client):
    assert client.get("/api/experiences/nope/tools").status_code == 404
