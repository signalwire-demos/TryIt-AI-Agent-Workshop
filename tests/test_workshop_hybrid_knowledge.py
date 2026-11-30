from experiences.workshop_staging import knowledge
from tests.fixtures.fake_search import fake_search  # noqa: F401 (fixture)

import config
import pytest


@pytest.fixture
def settings_factory(monkeypatch):
    def make(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        return config.Settings.from_env()
    return make


def test_params_use_sigmond_server(settings_factory):
    s = settings_factory(SIGMOND_SEARCH_URL="https://search.example", SIGMOND_SEARCH_USER="u",
                         SIGMOND_SEARCH_PASSWORD="p")
    p = knowledge.search_skill_params(s)
    assert p["remote_url"] == "https://u:p@search.example"
    assert p["index_name"] == "signalwire_unified"
    assert p["count"] == 5 and p["similarity_threshold"] == 0.2
    assert p["tool_name"] == "search_signalwire_knowledge"
    assert p["response_format_callback"] is knowledge.format_results

def test_not_configured_without_url(settings_factory):
    assert knowledge.configured(settings_factory(SIGMOND_SEARCH_URL="")) is False

def test_format_results_default_is_voice():
    out = knowledge.format_results("RESULTS", object(), "q", [])
    assert "never read" in out.lower() and out.endswith("RESULTS")


@pytest.mark.parametrize("channel,marker", [("chat", "only include urls"), ("audio", "never read")])
def test_real_handler_picks_note_from_request_global_data(fake_search, settings_factory, channel, marker):
    from signalwire import AgentBase
    fake_search(results=[{"content": "SWAIG is tool calling.", "score": 0.9,
                          "metadata": {"filename": "glossary", "section": "SWAIG"}}])
    a = AgentBase(name="t", route="/t")
    knowledge.add_search_skill(a, settings_factory(SIGMOND_SEARCH_URL="https://search.example"))
    fn = a._tool_registry._swaig_functions["search_signalwire_knowledge"]
    out = str(fn.handler({"query": "swaig"}, {"global_data": {"channel": channel}}).to_dict()["response"])
    assert marker in out.lower() and "SWAIG is tool calling." in out


def test_empty_index_env_falls_back_to_default(settings_factory):
    s = settings_factory(SIGMOND_SEARCH_URL="https://x", SIGMOND_SEARCH_INDEX="")
    assert knowledge.search_skill_params(s)["index_name"] == "signalwire_unified"


def test_skill_loads_and_searches(fake_search, settings_factory):
    from signalwire import AgentBase
    s = settings_factory(SIGMOND_SEARCH_URL="https://search.example")
    fake_search(results=[{"content": "SWAIG is tool calling.", "score": 0.9,
                          "metadata": {"filename": "glossary", "section": "SWAIG"}}])
    a = AgentBase(name="t", route="/t")
    a.add_skill("native_vector_search", knowledge.search_skill_params(s))
    fn = a._tool_registry._swaig_functions["search_signalwire_knowledge"]
    out = fn.handler({"query": "what is swaig"}, {}).to_dict()["response"]
    assert "SWAIG is tool calling." in str(out)

def test_unhealthy_server_raises(fake_search, settings_factory):
    from signalwire import AgentBase
    fake_search(healthy=False)
    with pytest.raises(ValueError):
        AgentBase(name="t", route="/t").add_skill(
            "native_vector_search",
            knowledge.search_skill_params(settings_factory(SIGMOND_SEARCH_URL="https://x")))

def test_empty_results_say_no_documented_answer(fake_search, settings_factory):
    from signalwire import AgentBase
    fake_search(results=[])
    a = AgentBase(name="t", route="/t")
    a.add_skill("native_vector_search",
                knowledge.search_skill_params(settings_factory(SIGMOND_SEARCH_URL="https://x")))
    fn = a._tool_registry._swaig_functions["search_signalwire_knowledge"]
    out = str(fn.handler({"query": "banana bread"}, {}).to_dict()["response"])
    assert "no documented answer" in out.lower()

def test_search_error_mid_call_does_not_raise(fake_search, settings_factory, monkeypatch):
    # healthy at load, then /search raises: the handler must return text, not raise
    from signalwire import AgentBase
    calls = fake_search(results=[{"content": "x", "score": 1, "metadata": {}}])
    a = AgentBase(name="t", route="/t")
    a.add_skill("native_vector_search",
                knowledge.search_skill_params(settings_factory(SIGMOND_SEARCH_URL="https://x")))
    # the skill reaches the server through _PublicSession, not a module-level requests
    import signalwire.utils.url_validator as uv, requests
    monkeypatch.setattr(uv._PublicSession, "post", lambda *a, **k: (_ for _ in ()).throw(requests.ConnectionError()))
    fn = a._tool_registry._swaig_functions["search_signalwire_knowledge"]
    out = str(fn.handler({"query": "swaig"}, {}).to_dict()["response"])
    assert out.strip() and "Traceback" not in out
