"""M4: webhook stamp-chain session correlation + workshop-done flip.

Post-prompt payloads may arrive without a Call.session_id already set
(e.g. the Call row is missing entirely, or was created before any stamp
was known). _session_for_payload() resolves the right session in order:
(1) global_data.workshop_session_id / showcase_session_id, (2) SWMLVars
userVariables.showcase_session_id, (3) a ConnectedSpace lookup by
project_id. Once a workshop-complete call's session resolves, every
ConnectedSpace row for that session gets workshop_done_at stamped once.
"""

import db
from models import Call, ConnectedSpace


def _pp(call_id, **extra):
    return {"call_id": call_id, "post_prompt_data": {"parsed": [{"ok": True}]}, **extra}


def test_correlates_by_global_data_stamp(client, postprompt_auth):
    resp = client.post("/webhooks/postprompt", auth=postprompt_auth, json=_pp(
        "c-1", call_info={"global_data": {"workshop_session_id": "sess-1"}}))
    assert resp.status_code == 200

    s = db.SessionLocal()
    try:
        row = s.query(Call).filter_by(call_id="c-1").one()
    finally:
        s.close()
    assert row.session_id == "sess-1"


def test_correlates_by_project_fallback(client, postprompt_auth, connected_space_row):
    resp = client.post("/webhooks/postprompt", auth=postprompt_auth, json=_pp(
        "c-2", project_id="proj-2"))
    assert resp.status_code == 200

    s = db.SessionLocal()
    try:
        row = s.query(Call).filter_by(call_id="c-2").one()
    finally:
        s.close()
    assert row.session_id == "sess-2"


def test_two_concurrent_projects_never_cross(client, client2, postprompt_auth, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)

    r1 = client.post("/api/space/connect", json={
        "space": "a.signalwire.com", "project_id": "proj-A", "token": "tok"})
    r2 = client2.post("/api/space/connect", json={
        "space": "b.signalwire.com", "project_id": "proj-B", "token": "tok"})
    assert r1.status_code == 200 and r2.status_code == 200

    s = db.SessionLocal()
    try:
        sess_a = s.query(ConnectedSpace).filter_by(project_id="proj-A").one().session_id
        sess_b = s.query(ConnectedSpace).filter_by(project_id="proj-B").one().session_id
    finally:
        s.close()
    assert sess_a != sess_b

    client.post("/webhooks/postprompt", auth=postprompt_auth,
                json=_pp("call-A", project_id="proj-A"))
    client.post("/webhooks/postprompt", auth=postprompt_auth,
                json=_pp("call-B", project_id="proj-B"))

    s = db.SessionLocal()
    try:
        call_a = s.query(Call).filter_by(call_id="call-A").one()
        call_b = s.query(Call).filter_by(call_id="call-B").one()
    finally:
        s.close()
    assert call_a.session_id == sess_a
    assert call_b.session_id == sess_b


def test_complete_postprompt_flips_workshop_done(client, postprompt_auth, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)

    r = client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "proj-done", "token": "tok"})
    assert r.status_code == 200

    s = db.SessionLocal()
    try:
        row = s.query(ConnectedSpace).filter_by(project_id="proj-done").one()
        sid = row.session_id
        assert row.workshop_done_at is None
    finally:
        s.close()

    agent = client.app.state.workshop_agents["complete"]
    swml_auth = agent.get_basic_auth_credentials()
    client.post(f"/agents/workshop/complete?sid={sid}", json={
        "call": {"call_id": "call-done-1"},
    }, auth=swml_auth)

    resp = client.post("/webhooks/postprompt", auth=postprompt_auth,
                        json=_pp("call-done-1"))
    assert resp.status_code == 200

    s = db.SessionLocal()
    try:
        row = s.query(ConnectedSpace).filter_by(project_id="proj-done").one()
        first_done = row.workshop_done_at
    finally:
        s.close()
    assert first_done is not None

    # A duplicate finale post-prompt (e.g. a webhook retry) must not error
    # or re-flip workshop_done_at to a later timestamp.
    resp2 = client.post("/webhooks/postprompt", auth=postprompt_auth,
                         json=_pp("call-done-1"))
    assert resp2.status_code == 200

    s = db.SessionLocal()
    try:
        row = s.query(ConnectedSpace).filter_by(project_id="proj-done").one()
        assert row.workshop_done_at == first_done
    finally:
        s.close()
