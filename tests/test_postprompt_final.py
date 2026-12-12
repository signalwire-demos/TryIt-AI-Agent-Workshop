"""M11: GET /api/postprompt/final -- the workshop review modal's poll target.

Pins the donor's (SDK Workshop main.py:701-711) ready/not-ready semantics on
the merged, session-scoped backend: 200 + {"found": False, "ready": False}
before any finale call for this session, and the normalized record (via
workshop/normalize.py) once the finale agent's post-prompt has landed.
"""


def test_postprompt_final_not_ready_before_any_call(client):
    resp = client.get("/api/postprompt/final")
    assert resp.status_code == 200
    body = resp.json()
    assert body["found"] is False
    assert body["ready"] is False
    assert body["call"] is None
    assert "agent_graph" in body


def test_postprompt_final_scoped_to_this_session(client):
    """A finale call tagged with a DIFFERENT session must not satisfy this
    session's poll -- one attendee's review modal must never show another
    attendee's transcript."""
    agent = client.app.state.workshop_agents["complete"]
    swml_auth = agent.get_basic_auth_credentials()
    client.post("/agents/workshop/complete?sid=some-other-session", json={
        "call": {"call_id": "call-other"},
    }, auth=swml_auth)
    client.post("/webhooks/postprompt", auth=("pp", "pppw"), json={
        "call_id": "call-other",
        "post_prompt_data": {"parsed": [{"summary": "not mine"}]},
    })

    resp = client.get("/api/postprompt/final")
    body = resp.json()
    assert body["found"] is False
    assert body["ready"] is False


def test_postprompt_final_ready_after_finale_call(client):
    sid = client.cookies.get("__Host-sw_session")
    if not sid:
        # Cookie is set on first response; make one to establish it.
        client.get("/api/workshop/status")
        sid = client.cookies.get("__Host-sw_session")

    agent = client.app.state.workshop_agents["complete"]
    swml_auth = agent.get_basic_auth_credentials()
    client.post(f"/agents/workshop/complete?sid={sid}", json={
        "call": {"call_id": "call-final-1"},
    }, auth=swml_auth)
    resp = client.post("/webhooks/postprompt", auth=("pp", "pppw"), json={
        "call_id": "call-final-1",
        "post_prompt_data": {"parsed": [{"summary": "built buddy end to end"}]},
        "call_log": [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello!", "latency": 900},
        ],
    })
    assert resp.status_code == 200

    resp = client.get("/api/postprompt/final")
    assert resp.status_code == 200
    body = resp.json()
    assert body["found"] is True
    assert body["ready"] is True
    call = body["call"]
    assert call["call_id"] == "call-final-1"
    assert call["summary"]["parsed"] == [{"summary": "built buddy end to end"}]
    assert call["transcript"][0]["role"] == "user"
    assert "raw" not in call
    assert "agent_graph" in body


def test_postprompt_final_not_ready_when_post_prompt_data_missing(client):
    """A Call row can exist (call-start recorded it) before the post-prompt
    webhook lands; the finale button must stay disabled until then."""
    sid = client.cookies.get("__Host-sw_session")
    if not sid:
        client.get("/api/workshop/status")
        sid = client.cookies.get("__Host-sw_session")

    agent = client.app.state.workshop_agents["complete"]
    swml_auth = agent.get_basic_auth_credentials()
    client.post(f"/agents/workshop/complete?sid={sid}", json={
        "call": {"call_id": "call-final-2"},
    }, auth=swml_auth)

    resp = client.get("/api/postprompt/final")
    body = resp.json()
    assert body["found"] is False
    assert body["ready"] is False
