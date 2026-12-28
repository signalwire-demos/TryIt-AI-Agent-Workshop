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


def test_app_url_comes_from_the_environment(monkeypatch):
    _clear(monkeypatch, "SWML_PROXY_URL_BASE")
    monkeypatch.setenv("APP_URL", "https://tryit.example.com")
    s = Settings.from_env()
    assert s.app_url == "https://tryit.example.com"
    assert s.stable_public_host is True


def test_proxy_url_base_beats_app_url(monkeypatch):
    monkeypatch.setenv("APP_URL", "https://tryit.example.com")
    monkeypatch.setenv("SWML_PROXY_URL_BASE", "https://abc.trycloudflare.com")
    s = Settings.from_env()
    assert s.app_url == "https://abc.trycloudflare.com"
    assert s.stable_public_host is False


def test_no_url_env_leaves_app_url_empty(monkeypatch):
    _clear(monkeypatch, "SWML_PROXY_URL_BASE", "APP_URL")
    assert Settings.from_env().app_url == ""
