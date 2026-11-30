"""Boot safety: the app must start when Sigmond's search server is down."""
import logging

import pytest

KNOWLEDGE_SLUGS = {"staging-knowledge", "staging-complete",
                   "staging-complete-video", "help", "help-video"}


def _assert_degraded(app, caplog):
    assert set(app.state.staging_unavailable) == KNOWLEDGE_SLUGS
    mounted = app.state.workshop_agents
    assert "staging-hello" in mounted and "staging-tools" in mounted
    assert not KNOWLEDGE_SLUGS & set(mounted)
    warnings = [r.getMessage() for r in caplog.records
                if r.levelno == logging.WARNING and "staging" in r.getMessage().lower()]
    assert warnings
    for text in warnings:
        assert "@" not in text and "://" not in text
    from fastapi.testclient import TestClient
    with TestClient(app, base_url="https://testserver") as c:
        assert c.get("/").status_code == 200
        assert c.get("/staging").status_code == 200


@pytest.fixture
def boot_env(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/app.db")
    for name, f in (("UTILITY_DB_PATH", "v.db"), ("UTILITY_STATE_DB_PATH", "s.db"),
                    ("CABBY_DB_PATH", "c.db"), ("HOUSECALL_DB_PATH", "h.db"),
                    ("PENNY_DB_PATH", "p.db")):
        monkeypatch.setenv(name, str(tmp_path / f))


def test_unhealthy_server_skips_knowledge_agents(boot_env, fake_search, caplog):
    fake_search(healthy=False)
    from app import create_server
    with caplog.at_level(logging.WARNING):
        app = create_server().app
    _assert_degraded(app, caplog)


def test_unset_url_skips_knowledge_agents(boot_env, monkeypatch, caplog):
    for var in ("SIGMOND_SEARCH_URL", "SIGMOND_SEARCH_USER",
                "SIGMOND_SEARCH_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    from app import create_server
    with caplog.at_level(logging.WARNING):
        app = create_server().app
    _assert_degraded(app, caplog)


def test_healthy_server_mounts_everything(_app):
    assert _app.state.staging_unavailable == []
    assert KNOWLEDGE_SLUGS <= set(_app.state.workshop_agents)


def test_empty_url_means_not_configured(boot_env, monkeypatch, caplog):
    # A child process gets "" (not absent) so load_dotenv() cannot refill it.
    monkeypatch.setenv("SIGMOND_SEARCH_URL", "")
    from config import Settings
    from experiences.workshop_staging import knowledge
    assert knowledge.configured(Settings.from_env()) is False
    from app import create_server
    with caplog.at_level(logging.WARNING):
        app = create_server().app
    _assert_degraded(app, caplog)


def test_skipped_version_is_offline_in_relay_and_staging_page(
        boot_env, fake_search, monkeypatch):
    fake_search(healthy=False)
    # Fake house creds only so the creds dependency passes; the offline check
    # answers before anything is provisioned, so nothing is ever contacted.
    monkeypatch.setenv("SIGNALWIRE_SPACE_NAME", "fake")
    monkeypatch.setenv("SIGNALWIRE_PROJECT_ID", "fake-project")
    monkeypatch.setenv("SIGNALWIRE_TOKEN", "fake-token")
    from fastapi.testclient import TestClient
    from app import create_server
    from experiences.workshop_staging.steps_meta import OFFLINE_PROMPT
    app = create_server().app
    with TestClient(app, base_url="https://testserver") as c:
        r = c.get("/api/relay/config", params={"route": "/staging-knowledge"})
        assert r.status_code == 503
        assert r.json() == {"error": "This version is offline right now."}
        page = c.get("/staging").text
        assert OFFLINE_PROMPT in page
        assert "ask Sigmond what tool calling is" not in page
        assert "say hello to Sigmond" in page


def test_skip_debug_log_has_no_url(boot_env, fake_search, caplog):
    fake_search(healthy=False)
    from app import create_server
    with caplog.at_level(logging.DEBUG):
        create_server()
    text = "\n".join(r.getMessage() for r in caplog.records
                     if "staging agent" in r.getMessage())
    assert "failed at" in text
    assert "search.example" not in text
