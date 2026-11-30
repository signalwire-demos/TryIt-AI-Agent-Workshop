"""M5: /api/workshop/status -- session-scoped workshop progress for the SPA
and overlay. Fresh session shows nothing done; connecting a space flips
`connected`; the Task 4 postprompt completion flow flips `workshop_done`.
"""

from swx import creds as credsmod


def test_fresh_session_shows_nothing_done(client):
    resp = client.get("/api/workshop/status")
    assert resp.status_code == 200
    assert resp.json() == {"connected": False, "workshop_done": False, "claimed": []}


def test_connected_after_space_connect(client, monkeypatch):
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    r = client.post("/api/space/connect", json={
        "space": "a.signalwire.com", "project_id": "proj-A", "token": "tok"})
    assert r.status_code == 200

    resp = client.get("/api/workshop/status")
    body = resp.json()
    assert body["connected"] is True
    assert body["workshop_done"] is False
    assert body["claimed"] == []


def test_workshop_done_after_completion_flow(client, monkeypatch, postprompt_auth):
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    r = client.post("/api/space/connect", json={
        "space": "a.signalwire.com", "project_id": "proj-A", "token": "tok"})
    assert r.status_code == 200

    import db
    from models import ConnectedSpace
    s = db.SessionLocal()
    try:
        sid = s.query(ConnectedSpace).filter_by(project_id="proj-A").one().session_id
    finally:
        s.close()

    # Drive the real finale agent SWML endpoint (stamps the Call row's
    # experience="workshop-complete" + session_id) before the post-prompt
    # webhook lands, matching the M4 completion flow in
    # tests/test_webhook_correlation.py.
    agent = client.app.state.workshop_agents["complete"]
    swml_auth = agent.get_basic_auth_credentials()
    client.post(f"/agents/workshop/complete?sid={sid}", json={
        "call": {"call_id": "call-status-done"},
    }, auth=swml_auth)

    resp = client.post("/webhooks/postprompt", auth=postprompt_auth, json={
        "call_id": "call-status-done",
        "post_prompt_data": {"parsed": [{"ok": True}]},
    })
    assert resp.status_code == 200

    body = client.get("/api/workshop/status").json()
    assert body["connected"] is True
    assert body["workshop_done"] is True
    assert body["claimed"] == []
