"""Tier 2: prove the schema actually builds on Postgres, not just SQLite.

The rest of the suite runs on SQLite (see conftest._app), which is permissive
about column types in ways Postgres is not. `db.init_db()` calls
`Base.metadata.create_all()` during `create_server()`, so a type Postgres
rejects does not fail a test — it fails the first production boot, after
deploy, with the app already taking traffic.

Skipped unless TEST_DATABASE_URL points at a scratch database. In CI:

    TEST_DATABASE_URL=postgresql://... pytest tests/test_postgres_boot.py
"""
import os

import pytest

PG_URL = os.getenv("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not PG_URL.startswith(("postgres://", "postgresql://")),
    reason="set TEST_DATABASE_URL to a Postgres scratch database")


@pytest.fixture
def _pg_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", PG_URL)
    monkeypatch.setenv("UTILITY_DB_PATH", f"{tmp_path}/volt_electric.db")
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", f"{tmp_path}/volt_state.db")
    for var in ("SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_PROJECT_ID",
                "SIGNALWIRE_TOKEN", "SWML_PROXY_URL_BASE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("APP_URL", "https://showcase.example.com")


def test_create_all_succeeds_on_postgres(_pg_env):
    from app import create_server
    create_server()


def test_every_model_roundtrips_on_postgres(_pg_env):
    """create_all() succeeding is not the same as the columns being usable —
    JSON and timezone-aware DateTime are the two that differ most between
    SQLite and Postgres, and both are load-bearing here (Call.raw_payload,
    EngagementEvent.created_at)."""
    from app import create_server
    create_server()

    import db
    from models import Call, ConnectedSpace, EngagementEvent

    s = db.SessionLocal()
    try:
        s.add(Call(call_id="pg-roundtrip", session_id="sess-pg",
                   experience="workshop-complete",
                   raw_payload={"nested": {"list": [1, 2, 3]}}))
        s.add(EngagementEvent(session_id="sess-pg", event_type="pg-test",
                              data={"k": "v"}))
        s.add(ConnectedSpace(session_id="sess-pg", project_id="proj-pg",
                             space_name="pg.signalwire.com"))
        s.commit()

        row = s.query(Call).filter_by(call_id="pg-roundtrip").one()
        assert row.raw_payload["nested"]["list"] == [1, 2, 3]
        assert row.started_at.tzinfo is not None, "lost timezone on Postgres"

        s.query(Call).filter_by(call_id="pg-roundtrip").delete()
        s.query(EngagementEvent).filter_by(session_id="sess-pg").delete()
        s.query(ConnectedSpace).filter_by(session_id="sess-pg").delete()
        s.commit()
    finally:
        s.close()
