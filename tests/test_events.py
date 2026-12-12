from datetime import datetime, timedelta, timezone

import db as dbmod
from models import EngagementEvent


def test_post_event(client):
    r = client.post("/api/events", json={
        "event_type": "call_started", "experience": "concierge", "data": {"x": 1}})
    assert r.status_code == 200
    sid = client.cookies.get("__Host-sw_session")
    s = dbmod.SessionLocal()
    try:
        ev = s.query(EngagementEvent).filter_by(event_type="call_started").one()
        assert ev.session_id == sid
    finally:
        s.close()


def test_event_data_over_2kb_rejected(client):
    r = client.post("/api/events", json={
        "event_type": "call_started", "experience": "concierge",
        "data": {"blob": "x" * 3000}})
    assert r.status_code == 413


def test_events_ip_rate_limited(client):
    client.app.state.settings.events_rate_limit = 2
    if hasattr(client.app.state, "rate_limiters"):
        del client.app.state.rate_limiters
    headers = {"x-forwarded-for": "7.7.7.7"}
    assert client.post("/api/events", json={"event_type": "a"}, headers=headers).status_code == 200
    assert client.post("/api/events", json={"event_type": "a"}, headers=headers).status_code == 200
    r = client.post("/api/events", json={"event_type": "a"}, headers=headers)
    assert r.status_code == 429


def test_events_global_rate_limited(client):
    """Different IPs and sessions share one process-wide ceiling, mirroring
    test_token_global_ceiling in test_token_api.py."""
    from fastapi.testclient import TestClient

    client.app.state.settings.events_global_rate_limit = 1
    if hasattr(client.app.state, "rate_limiters"):
        del client.app.state.rate_limiters

    def fresh_request(ip):
        with TestClient(client.app, base_url="https://testserver") as c:
            return c.post("/api/events", json={"event_type": "a"},
                          headers={"x-forwarded-for": ip})

    assert fresh_request("3.3.3.3").status_code == 200
    assert fresh_request("4.4.4.4").status_code == 429


def test_old_events_pruned_on_write(client):
    s = dbmod.SessionLocal()
    try:
        old = EngagementEvent(session_id="old-sid", event_type="stale",
                              experience=None, data=None)
        # SQLite (used in tests) round-trips DateTime(timezone=True) as
        # naive -- every row, including fresh ones via the created_at
        # default, ends up stored without tzinfo. Match that here so the
        # comparison against a tz-aware cutoff behaves like it does against
        # real data instead of comparing apples to oranges.
        old.created_at = (datetime.now(timezone.utc) - timedelta(days=40)).replace(tzinfo=None)
        s.add(old)
        s.commit()
    finally:
        s.close()

    r = client.post("/api/events", json={"event_type": "fresh"})
    assert r.status_code == 200

    s = dbmod.SessionLocal()
    try:
        # Assert on event_type, not id: SQLite reuses a deleted row's
        # rowid for the next insert, so an id-based existence check
        # would pass even if pruning silently no-op'd.
        assert s.query(EngagementEvent).filter_by(event_type="stale").first() is None
        assert s.query(EngagementEvent).filter_by(event_type="fresh").one()
    finally:
        s.close()
