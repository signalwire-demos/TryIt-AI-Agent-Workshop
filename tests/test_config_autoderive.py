"""Config fallbacks that remove manual setup steps from the migration."""
from config import Settings


def _clear(monkeypatch, *names):
    for n in names:
        monkeypatch.delenv(n, raising=False)


def test_signalwire_space_alias_is_accepted(monkeypatch):
    """The SDK Workshop called this SIGNALWIRE_SPACE. Migrated deployments
    still have it set; without the alias, house creds silently vanish and
    anonymous browser calling turns itself off with no error."""
    _clear(monkeypatch, "SIGNALWIRE_SPACE_NAME")
    monkeypatch.setenv("SIGNALWIRE_SPACE", "demo")
    assert Settings.from_env().sw_host == "demo.signalwire.com"


def test_space_name_wins_over_legacy_alias(monkeypatch):
    monkeypatch.setenv("SIGNALWIRE_SPACE_NAME", "new")
    monkeypatch.setenv("SIGNALWIRE_SPACE", "old")
    assert Settings.from_env().sw_host == "new.signalwire.com"


def test_house_creds_come_up_from_the_alias(monkeypatch):
    _clear(monkeypatch, "SIGNALWIRE_SPACE_NAME")
    monkeypatch.setenv("SIGNALWIRE_SPACE", "demo")
    monkeypatch.setenv("SIGNALWIRE_PROJECT_ID", "proj")
    monkeypatch.setenv("SIGNALWIRE_TOKEN", "tok")
    assert Settings.from_env().house_creds == {
        "space": "demo.signalwire.com", "project_id": "proj", "token": "tok"}


def test_app_url_derived_from_replit_deployment_domain(monkeypatch):
    _clear(monkeypatch, "SWML_PROXY_URL_BASE", "APP_URL", "REPLIT_DEV_DOMAIN")
    monkeypatch.setenv("REPLIT_DOMAINS", "showcase.replit.app")
    s = Settings.from_env()
    assert s.app_url == "https://showcase.replit.app"
    assert s.stable_public_host is True


def test_app_url_derived_from_first_of_several_domains(monkeypatch):
    _clear(monkeypatch, "SWML_PROXY_URL_BASE", "APP_URL", "REPLIT_DEV_DOMAIN")
    monkeypatch.setenv("REPLIT_DOMAINS", "a.replit.app,b.replit.app")
    assert Settings.from_env().app_url == "https://a.replit.app"


def test_explicit_app_url_beats_replit_derivation(monkeypatch):
    _clear(monkeypatch, "SWML_PROXY_URL_BASE")
    monkeypatch.setenv("REPLIT_DOMAINS", "showcase.replit.app")
    monkeypatch.setenv("APP_URL", "https://custom.example.com")
    assert Settings.from_env().app_url == "https://custom.example.com"


def test_editor_preview_domain_derives_but_stays_unstable(monkeypatch):
    """Deriving the URL must not quietly enable provisioning behind the
    editor preview: a webhook written into a customer's Space pointing at
    replit.dev dies when the editor stops."""
    _clear(monkeypatch, "SWML_PROXY_URL_BASE", "APP_URL", "REPLIT_DOMAINS")
    monkeypatch.setenv("REPLIT_DEV_DOMAIN", "abc-123.worf.replit.dev")
    s = Settings.from_env()
    assert s.app_url == "https://abc-123.worf.replit.dev"
    assert s.stable_public_host is False


def test_no_replit_env_leaves_app_url_empty(monkeypatch):
    _clear(monkeypatch, "SWML_PROXY_URL_BASE", "APP_URL",
           "REPLIT_DOMAINS", "REPLIT_DEV_DOMAIN")
    assert Settings.from_env().app_url == ""
