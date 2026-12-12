import db as dbmod
from models import Call

PAYLOAD = {
    "call_id": "call-123",
    "post_prompt_data": {"parsed": [{"summary": "Asked about retail",
                                     "industry": "retail"}]},
    "call_info": {"call_id": "call-123"},
}


def post_pp(client, payload, auth=("pp", "pppw")):
    return client.post("/webhooks/postprompt", json=payload, auth=auth)


def test_webhook_requires_basic_auth(client):
    assert post_pp(client, PAYLOAD, auth=("pp", "wrong")).status_code == 401


def test_webhook_503_when_postprompt_password_unset(client):
    client.app.state.settings.postprompt_password = ""
    r = post_pp(client, PAYLOAD, auth=("postprompt", ""))
    assert r.status_code == 503


def test_webhook_upserts_call(client):
    assert post_pp(client, PAYLOAD).status_code == 200
    s = dbmod.SessionLocal()
    try:
        call = s.query(Call).filter_by(call_id="call-123").one()
        assert call.post_prompt_data["industry"] == "retail"
        assert call.ended_at is not None
        assert "retail" in call.summary
    finally:
        s.close()


def test_webhook_updates_existing_call(client):
    s = dbmod.SessionLocal()
    try:
        s.add(Call(call_id="call-123", experience="concierge", session_id="sess-1"))
        s.commit()
    finally:
        s.close()
    post_pp(client, PAYLOAD)
    s = dbmod.SessionLocal()
    try:
        calls = s.query(Call).filter_by(call_id="call-123").all()
        assert len(calls) == 1 and calls[0].session_id == "sess-1"
    finally:
        s.close()


def test_latest_call_endpoint(client):
    r = client.get("/api/calls/latest?experience=concierge")
    assert r.status_code == 200


def test_latest_call_scoped_to_session(client, client2):
    """Two visitors hitting the same server must never see each other's
    calls — the whole point of swapping user_id correlation for the
    cookie-derived session_id."""
    client.get("/health")
    client2.get("/health")
    sid1 = client.cookies.get("__Host-sw_session")
    sid2 = client2.cookies.get("__Host-sw_session")
    assert sid1 and sid2 and sid1 != sid2

    s = dbmod.SessionLocal()
    try:
        s.add(Call(call_id="call-a", experience="concierge", session_id=sid1))
        s.add(Call(call_id="call-b", experience="concierge", session_id=sid2))
        s.commit()
    finally:
        s.close()

    r1 = client.get("/api/calls/latest?experience=concierge")
    r2 = client2.get("/api/calls/latest?experience=concierge")
    assert r1.json()["call_id"] == "call-a"
    assert r2.json()["call_id"] == "call-b"


def test_webhook_401_when_header_missing(client):
    r = client.post("/webhooks/postprompt", json=PAYLOAD)
    assert r.status_code == 401


def test_webhook_401_on_malformed_base64(client):
    r = client.post("/webhooks/postprompt", json=PAYLOAD,
                    headers={"Authorization": "Basic not-base64!!"})
    assert r.status_code == 401


def test_webhook_401_on_wrong_username(client):
    assert post_pp(client, PAYLOAD, auth=("wronguser", "pppw")).status_code == 401


def test_postprompt_malformed_json_is_400(client):
    r = client.post(
        "/webhooks/postprompt",
        content=b"not json",
        headers={"Content-Type": "application/json"},
        auth=("pp", "pppw"),
    )
    assert r.status_code == 400


def test_postprompt_duplicate_insert_race_recovers(client):
    """The simple half of the race: a row already exists under call_id
    (as if a concurrent webhook won the get-or-create) -- postprompt must
    UPDATE it, not 500."""
    s = dbmod.SessionLocal()
    try:
        s.add(Call(call_id="race-1", experience="unknown"))
        s.commit()
    finally:
        s.close()

    r = post_pp(client, {**PAYLOAD, "call_id": "race-1", "call_info": {"call_id": "race-1"}})
    assert r.status_code == 200

    s = dbmod.SessionLocal()
    try:
        rows = s.query(Call).filter_by(call_id="race-1").all()
        assert len(rows) == 1
        assert rows[0].ended_at is not None
    finally:
        s.close()


def test_apply_postprompt_recovers_from_integrity_error(client):
    """Unit-tests the actual TOCTOU recovery: a session whose first lookup
    misses the row (simulating a stale read that ran before a concurrent
    winner's insert became visible) tries to insert a duplicate call_id,
    gets IntegrityError from the DB's unique constraint on commit, and the
    caller's rollback+retry must land as an update instead of a crash."""
    from sqlalchemy.exc import IntegrityError

    from routes.webhooks import _apply_postprompt

    winner = dbmod.SessionLocal()
    try:
        winner.add(Call(call_id="race-2", experience="unknown"))
        winner.commit()
    finally:
        winner.close()

    loser = dbmod.SessionLocal()
    try:
        real_query = loser.query
        state = {"missed": False}

        class _MissOnce:
            def filter_by(self, **kw):
                return self

            def one_or_none(self):
                state["missed"] = True
                return None

        def fake_query(*args, **kwargs):
            if not state["missed"]:
                return _MissOnce()
            return real_query(*args, **kwargs)

        loser.query = fake_query
        raised = False
        try:
            _apply_postprompt(loser, "race-2", {"summary": "hi"}, "hi", {"call_id": "race-2"})
        except IntegrityError:
            raised = True
            loser.rollback()
            loser.query = real_query
            _apply_postprompt(loser, "race-2", {"summary": "hi"}, "hi", {"call_id": "race-2"})
        assert raised, "expected the duplicate insert to raise IntegrityError"
    finally:
        loser.close()

    check = dbmod.SessionLocal()
    try:
        rows = check.query(Call).filter_by(call_id="race-2").all()
        assert len(rows) == 1
        assert rows[0].ended_at is not None
        assert rows[0].summary == "hi"
    finally:
        check.close()
