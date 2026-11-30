from config import Settings

def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("SIGNALWIRE_SPACE_NAME", "demo")
    monkeypatch.setenv("SIGNALWIRE_PROJECT_ID", "proj-123")
    monkeypatch.setenv("SIGNALWIRE_TOKEN", "PTtok")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///test.db")
    s = Settings.from_env()
    assert s.sw_host == "demo.signalwire.com"
    assert s.project_id == "proj-123"
    assert s.database_url == "sqlite:///test.db"

def test_settings_full_domain(monkeypatch):
    monkeypatch.setenv("SIGNALWIRE_SPACE_NAME", "demo.signalwire.com")
    s = Settings.from_env()
    assert s.sw_host == "demo.signalwire.com"

def test_app_url_proxy_base_precedence(monkeypatch):
    monkeypatch.delenv("SWML_PROXY_URL_BASE", raising=False)
    monkeypatch.delenv("APP_URL", raising=False)
    monkeypatch.setenv("SWML_PROXY_URL_BASE", "https://proxy.example.com")
    monkeypatch.setenv("APP_URL", "https://app.example.com")
    s = Settings.from_env()
    assert s.app_url == "https://proxy.example.com"

def test_app_url_fallback_to_app_url(monkeypatch):
    monkeypatch.delenv("SWML_PROXY_URL_BASE", raising=False)
    monkeypatch.delenv("APP_URL", raising=False)
    monkeypatch.setenv("APP_URL", "https://app.example.com")
    s = Settings.from_env()
    assert s.app_url == "https://app.example.com"

def test_health_endpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/t.db")
    # create_server() builds every live agent, including VoltElectricAgent,
    # which seeds a real SQLite file on first boot unless redirected.
    monkeypatch.setenv("UTILITY_DB_PATH", f"{tmp_path}/volt_electric.db")
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", f"{tmp_path}/volt_state.db")
    from fastapi.testclient import TestClient
    from app import create_server
    server = create_server()
    client = TestClient(server.app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "healthy"
    assert r.json()["app"] == "signalwire-showcase"


def test_dashboard_credentials_block_names_are_accepted(monkeypatch):
    """The Dashboard's copyable block says SIGNALWIRE_SPACE and
    SIGNALWIRE_API_TOKEN; pasted into secrets as-is, the house space must
    still be configured."""
    from config import Settings
    for var in ("SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("SIGNALWIRE_SPACE", "workshops.signalwire.com")
    monkeypatch.setenv("SIGNALWIRE_PROJECT_ID", "00000000-0000-4000-8000-00000000c0f1")
    monkeypatch.setenv("SIGNALWIRE_API_TOKEN", "swapi_" + "x" * 36)
    creds = Settings.from_env().house_creds
    assert creds and creds["token"] == "swapi_" + "x" * 36
    assert "workshops" in creds["space"]


def test_signalwire_token_wins_over_the_dashboard_alias(monkeypatch):
    from config import Settings
    monkeypatch.setenv("SIGNALWIRE_TOKEN", "swapi_" + "a" * 36)
    monkeypatch.setenv("SIGNALWIRE_API_TOKEN", "swapi_" + "b" * 36)
    assert Settings.from_env().token == "swapi_" + "a" * 36
