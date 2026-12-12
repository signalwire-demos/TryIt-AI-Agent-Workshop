import pytest
from fastapi import HTTPException


def test_new_session_cookie_minted(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert "__Host-sw_session" in client.cookies


def test_session_persists_across_requests(client):
    client.get("/health")
    sid1 = client.cookies.get("__Host-sw_session")
    client.get("/health")
    assert client.cookies.get("__Host-sw_session") == sid1


def test_store_ensure_and_sweep():
    from datetime import timedelta

    from sessions import SessionStore
    store = SessionStore(ttl_hours=1)
    rec = store.ensure("abc")
    assert rec["sw_creds"] is None and rec["token_mints"] == []
    # Backdate past the TTL to simulate staleness (ttl_hours=0 no longer
    # means "instantly stale" -- it falls back to the default instead, see
    # test_session_ttl_zero_falls_back_to_default).
    rec["last_seen"] -= timedelta(hours=2)
    store.sweep()
    assert store.get("abc") is None


def test_session_ttl_zero_falls_back_to_default():
    from sessions import SessionStore
    s = SessionStore(ttl_hours=0)
    assert s.ttl.total_seconds() == 12 * 3600


def test_sweep_keeps_fresh_sessions():
    from sessions import SessionStore
    s = SessionStore(ttl_hours=12)
    s.ensure("abc")
    s.sweep()
    assert s.get("abc") is not None


def test_require_connected_space_403():
    from sessions import require_connected_space

    class FakeState:
        session_id = "nope-no-record"

    class FakeRequest:
        state = FakeState()

    with pytest.raises(HTTPException) as e:
        require_connected_space(FakeRequest())
    assert e.value.status_code == 403
    assert e.value.detail == {"needs_connected": True}
