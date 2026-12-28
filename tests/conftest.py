import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from tests.fixtures.fake_search import fake_search  # noqa: F401 (fixture)


@pytest.fixture(autouse=True, scope="session")
def _demo_dbs_out_of_the_repo(tmp_path_factory):
    """Session-wide default for every demo's SQLite path.

    Several tests boot the app or an agent outside the _app fixture, and each
    such boot used to leave cabby.db, housecall.db, penny.db, showcase.db and
    volt_electric.db in the repo root. Tests that set their own paths with
    monkeypatch still win; this only covers the ones that forgot.
    """
    import os
    d = tmp_path_factory.mktemp("demo-dbs")
    defaults = {
        "DATABASE_URL": f"sqlite:///{d}/showcase.db",
        "UTILITY_DB_PATH": f"{d}/volt_electric.db",
        "UTILITY_STATE_DB_PATH": f"{d}/volt_state.db",
        "CABBY_DB_PATH": f"{d}/cabby.db",
        "HOUSECALL_DB_PATH": f"{d}/housecall.db",
        "PENNY_DB_PATH": f"{d}/penny.db",
    }
    saved = {k: os.environ.get(k) for k in defaults}
    for k, v in defaults.items():
        os.environ.setdefault(k, v)
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(autouse=True)
def _no_live_line_discovery(monkeypatch):
    """Keep workshop-line discovery off the wire, and uncached, by default.

    effective_numbers() falls back to reading the lines off the house space
    (workshop_lines.discovered_numbers). Tests that set fake house creds would
    otherwise make a real request to house.signalwire.com — the one thing the
    _app fixture's "nothing can make a real network call" rule exists to stop —
    and the result is cached process-wide, so one test's answer would leak into
    the next. Stub it to "no lines", which is what every pre-existing test
    assumes, and clear the cache around each test. `discovery` opts back in.
    """
    import workshop_lines
    from swx import provision
    workshop_lines.forget_discovered()
    monkeypatch.setattr(provision, "discover_workshop_lines",
                        lambda creds, slugs: {})
    yield
    workshop_lines.forget_discovered()


@pytest.fixture
def discovery(monkeypatch):
    """Opt back in to line discovery with a canned space answer.

    Returns a callable: `discovery({"hello": "+1555..."})` makes the house
    space report exactly those lines, and records the calls it received so a
    test can assert the result was cached rather than re-walked.
    """
    from swx import provision
    seen = []

    def _install(numbers, boom=None):
        def fake(creds, slugs):
            seen.append(creds)
            if boom is not None:
                raise boom
            return {s: n for s, n in numbers.items() if s in slugs}
        monkeypatch.setattr(provision, "discover_workshop_lines", fake)
        return seen

    return _install


@pytest.fixture(autouse=True)
def _fresh_api_budgets():
    """api_budget counts are process-wide; one test's calls must not spend
    another's budget."""
    import api_budget
    api_budget.reset()
    yield
    api_budget.reset()


@pytest.fixture(autouse=True)
def _sigmond_search_fake(fake_search, monkeypatch):
    """create_server() builds the hybrid v3/v4 agents, whose native_vector_search
    skill health-checks Sigmond's search server at construction. Point it at a
    fake so no test ever touches the network. Tests may re-patch fake_search."""
    monkeypatch.setenv("SIGMOND_SEARCH_URL", "https://search.example")
    fake_search()


@pytest.fixture
def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/app.db")
    # create_server() eagerly builds every live agent, including
    # VoltElectricAgent, which seeds a real SQLite file on first boot.
    # Without this, every test using `client`/`_app` would leave
    # volt_electric.db/volt_state.db behind in the app root.
    monkeypatch.setenv("UTILITY_DB_PATH", f"{tmp_path}/volt_electric.db")
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", f"{tmp_path}/volt_state.db")
    # Same reasoning as UTILITY_DB_PATH above: CabbyAgent seeds a real
    # SQLite file (bookings) on first boot too.
    monkeypatch.setenv("CABBY_DB_PATH", f"{tmp_path}/cabby.db")
    # HouseCallAgent seeds its listings into SQLite on boot, too.
    monkeypatch.setenv("HOUSECALL_DB_PATH", f"{tmp_path}/housecall.db")
    # PennyAgent opens its reservation book on boot as well.
    monkeypatch.setenv("PENNY_DB_PATH", f"{tmp_path}/penny.db")
    monkeypatch.setenv("POSTPROMPT_AUTH_USER", "pp")
    monkeypatch.setenv("POSTPROMPT_AUTH_PASSWORD", "pppw")
    monkeypatch.setenv("ADMIN_EMAIL", "admin@sw.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "adminpw")
    # Hermetic tests: nothing in the app may ever see real SignalWire creds.
    for var in ("SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_PROJECT_ID",
                "SIGNALWIRE_TOKEN", "APP_URL", "SWML_PROXY_URL_BASE"):
        monkeypatch.delenv(var, raising=False)
    # A stable fake domain so provisioning ("Add it to your space") renders
    # by default. sw_host/project_id/token stay unset above, so nothing can
    # make a real network call. Tests that need the unstable-host path
    # override settings.app_url directly.
    monkeypatch.setenv("APP_URL", "https://showcase.example.com")
    from app import create_server
    return create_server().app


@pytest.fixture
def client(_app):
    from fastapi.testclient import TestClient
    # Session cookies are Secure-flagged (see sessions.py); TestClient's
    # cookie jar only resends Secure cookies over an https base_url.
    # Entering as a context manager runs the app's startup handlers (e.g.
    # AgentServer's catch-all route, which resolves agent routes requested
    # without a trailing slash) so tests see the same routing production does.
    with TestClient(_app, base_url="https://testserver") as c:
        yield c


@pytest.fixture
def client2(_app):
    """A second visitor hitting the SAME running app/STORE as `client`,
    with its own independent cookie jar -- proves session-scoped data
    (calls, events) never leaks across visitors."""
    from fastapi.testclient import TestClient
    with TestClient(_app, base_url="https://testserver") as c:
        yield c


@pytest.fixture
def postprompt_auth():
    """Basic-auth tuple matching the POSTPROMPT_AUTH_USER/PASSWORD env vars
    the _app fixture sets, for hitting /webhooks/postprompt in tests."""
    return ("pp", "pppw")


@pytest.fixture
def connected_space_row(client):
    """Inserts a ConnectedSpace row directly (session "sess-2" <-> project
    "proj-2"), independent of any client's own cookie session -- the
    postprompt webhook path correlates by project_id alone, never by the
    caller's session cookie."""
    import db
    from models import ConnectedSpace
    s = db.SessionLocal()
    try:
        row = ConnectedSpace(session_id="sess-2", project_id="proj-2",
                              space_name="demo.signalwire.com")
        s.add(row)
        s.commit()
        s.refresh(row)
    finally:
        s.close()
    return row
