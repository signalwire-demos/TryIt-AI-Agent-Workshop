"""Auto-provisioned secrets close three silent-failure modes.

As a manual env var, each of these produces no error when absent, only an app
that connects calls and records nothing, or 401s every inbound call after a
restart. These tests guarantee each is generated once and remembered.
"""
import os

import pytest

import app_secrets
from config import Settings


@pytest.fixture
def _db(tmp_path, monkeypatch):
    import db as dbmod
    for _name, (env_var, _n) in app_secrets._MANAGED.items():
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.delenv("SWML_BASIC_AUTH_USER", raising=False)
    # Earlier tests in the session may have exported self-generated values;
    # start each case from a clean slate.
    monkeypatch.setattr(app_secrets, "_SELF_EXPORTED", set())
    dbmod.init_db(f"sqlite:///{tmp_path}/secrets.db")
    return dbmod


def test_generates_and_persists_when_env_unset(_db):
    s1 = Settings()
    origin = app_secrets.materialize(s1)
    assert origin == {"swml_auth_password": "generated",
                      "postprompt_password": "generated",
                      "admin_password": "generated",
                      "swaig_secret": "generated"}
    assert s1.swml_auth_password and s1.postprompt_password

    # A restart must reuse the same values, not mint new ones: the SWML
    # password is baked into every URL already written into a SignalWire
    # Space, so regenerating it 401s every inbound call.
    s2 = Settings()
    assert app_secrets.materialize(s2) == {"swml_auth_password": "stored",
                                           "postprompt_password": "stored",
                                           "admin_password": "stored",
                                           "swaig_secret": "stored"}
    # Same for the SWAIG tool-token secret: a new one would invalidate the
    # tool tokens of every call in progress across a restart.
    assert s2.swaig_secret == s1.swaig_secret
    assert s2.swml_auth_password == s1.swml_auth_password
    assert s2.postprompt_password == s1.postprompt_password


def test_env_var_always_wins(_db, monkeypatch):
    monkeypatch.setenv("SWML_BASIC_AUTH_PASSWORD", "operator-chosen")
    s = Settings()
    origin = app_secrets.materialize(s)
    assert origin["swml_auth_password"] == "env"
    assert s.swml_auth_password == "operator-chosen"


def test_exports_swml_pair_to_environ(_db):
    """The SDK reads these from os.environ at agent-construction time, so
    materialize() has to export them, not just set them on Settings."""
    s = Settings()
    app_secrets.materialize(s)
    assert os.environ["SWML_BASIC_AUTH_PASSWORD"] == s.swml_auth_password
    assert os.environ["SWML_BASIC_AUTH_USER"] == s.swml_auth_user


def test_exports_swaig_secret_for_every_agent(_db):
    """signalwire-sdk 3.5 reads SIGNALWIRE_SWAIG_SECRET in every AgentBase to
    sign per-call tool tokens; Penny refuses to start without it."""
    s = Settings()
    app_secrets.materialize(s)
    assert len(s.swaig_secret) >= 32
    assert os.environ["SIGNALWIRE_SWAIG_SECRET"] == s.swaig_secret


def test_no_visitor_credentials_are_ever_stored(_db):
    """Connected-space tokens must stay in process memory — persisting them
    would break Replit publishes (deploy scans the filesystem)."""
    from models import AppSecret
    s = Settings()
    app_secrets.materialize(s)
    session = _db.SessionLocal()
    try:
        names = {r.name for r in session.query(AppSecret).all()}
    finally:
        session.close()
    assert names == set(app_secrets._MANAGED)


def test_admin_credentials_surfaced_only_when_generated(_db, monkeypatch):
    s = Settings(admin_email="admin@sw.com")
    app_secrets.materialize(s)
    assert app_secrets.admin_credentials(s) == ("admin@sw.com", s.admin_password)

    # Operator-supplied password: nothing to announce, and echoing it into
    # the logs would be a needless disclosure.
    monkeypatch.setenv("ADMIN_PASSWORD", "chosen")
    s2 = Settings(admin_email="admin@sw.com")
    app_secrets.materialize(s2)
    assert app_secrets.admin_credentials(s2) is None

    # No username -> /admin stays closed, so there is no login to surface.
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    assert app_secrets.admin_credentials(Settings(admin_password="x")) is None


def test_postprompt_url_is_built_once_secrets_exist(_db):
    """The headline fix: with a password auto-provisioned, an app that has a
    public URL always gets a post-prompt callback."""
    from app import _postprompt_url
    s = Settings(app_url="https://showcase.example.com")
    app_secrets.materialize(s)
    url = _postprompt_url(s)
    assert url is not None
    assert url.startswith(f"https://{s.postprompt_user}:{s.postprompt_password}@")
    assert url.endswith("showcase.example.com/webhooks/postprompt")


def test_postprompt_url_none_without_app_url(_db):
    from app import _postprompt_url
    s = Settings(app_url="")
    app_secrets.materialize(s)
    assert _postprompt_url(s) is None


def test_agents_receive_postprompt_url_with_nothing_configured(tmp_path, monkeypatch):
    """End-to-end: a deploy with NO secrets set must still wire post-prompt.

    This is the regression that matters. Previously an unset
    POSTPROMPT_AUTH_PASSWORD meant set_post_prompt_url() was never called, and
    the only symptom was summaries never arriving. Asserted on a real
    create_server() because the bug lived in the wiring, not the helper.
    """
    for var in ("SWML_BASIC_AUTH_PASSWORD", "POSTPROMPT_AUTH_PASSWORD",
                "ADMIN_PASSWORD", "APP_URL", "SWML_PROXY_URL_BASE",
                "SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_SPACE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(app_secrets, "_SELF_EXPORTED", set())
    monkeypatch.setenv("REPLIT_DOMAINS", "showcase.replit.app")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/e2e.db")
    monkeypatch.setenv("UTILITY_DB_PATH", f"{tmp_path}/v1.db")
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", f"{tmp_path}/v2.db")

    from app import create_server
    server = create_server()

    # The SDK keeps it here; an agent with this unset posts no summary.
    for slug, agent in server.app.state.workshop_agents.items():
        url = getattr(agent, "_post_prompt_url_override", None)
        assert url, f"workshop/{slug} has no post-prompt URL"
        assert url.endswith("showcase.replit.app/webhooks/postprompt"), slug
    for key, agent in server.app.state.agents.items():
        if getattr(agent, "owns_post_prompt", False):
            # Riverside and the claims agent use their own on_summary for chat/voice
            # handoffs, so they keep the SDK's default post-prompt route, not the shared sink.
            assert not getattr(agent, "_post_prompt_url_override", None), key
            continue
        assert getattr(agent, "_post_prompt_url_override", None), key

    # And the SWML password the SDK saw is ours, not a per-process random one
    # that would 401 every inbound call after the next restart.
    assert (os.environ["SWML_BASIC_AUTH_PASSWORD"]
            == server.app.state.settings.swml_auth_password)
