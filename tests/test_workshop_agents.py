def test_workshop_postprompt_creates_call_row(client):
    """Call-start SWML request (sid on the query string, mirroring the
    provisioned resource URL) must record a Call row via WorkshopStampMixin
    -> record_call_start; the post-prompt webhook then upserts the same row
    by call_id. Pins the M1/M2 wiring contract end to end."""
    agent = client.app.state.workshop_agents["complete"]
    swml_auth = agent.get_basic_auth_credentials()
    client.post("/agents/workshop/complete?sid=sess-abc", json={
        "call": {"call_id": "call-w1"},
    }, auth=swml_auth)
    resp = client.post("/webhooks/postprompt", auth=("pp", "pppw"), json={
        "call_id": "call-w1",
        "post_prompt_data": {"parsed": [{"summary": "built buddy"}]},
    })
    assert resp.status_code == 200

    from models import Call
    import db
    s = db.SessionLocal()
    try:
        row = s.query(Call).filter_by(call_id="call-w1").one()
    finally:
        s.close()
    assert row.experience == "workshop-complete"
    assert row.session_id == "sess-abc"
    assert row.post_prompt_data


def test_workshop_postprompt_sid_wins_over_populated_uservariables(client):
    """extract_user_vars() returns the FIRST non-empty candidate dict, and
    vars.userVariables is checked before call.user_variables. A phone call
    whose body already carries a non-empty (but sid-less) vars.userVariables
    must not let that dict win over the query-string sid -- record_call_start
    would otherwise see the sid-less dict and write session_id=None, even
    though the SWML response's global_data.workshop_session_id correctly
    carries sess-xyz. Guards a gap in _with_sid_stamped."""
    agent = client.app.state.workshop_agents["complete"]
    swml_auth = agent.get_basic_auth_credentials()
    client.post("/agents/workshop/complete?sid=sess-xyz", json={
        "call": {"call_id": "call-w2"},
        "vars": {"userVariables": {"foo": "bar"}},
    }, auth=swml_auth)

    from models import Call
    import db
    s = db.SessionLocal()
    try:
        row = s.query(Call).filter_by(call_id="call-w2").one()
    finally:
        s.close()
    assert row.session_id == "sess-xyz"


def test_browser_call_on_shared_handler_records_session_from_uservariables(client):
    """The house space's shared workshop handler has no ?sid= in its URL; the
    browser dial carries the session as userVariables.showcase_session_id.
    /admin's funnel counts distinct Call.session_id and postprompt_final looks
    calls up by it, so the row must carry the real session, and the SWML must
    stamp it into global_data for the SWAIG and post-prompt correlation."""
    agent = client.app.state.workshop_agents["hello"]
    resp = client.post("/agents/workshop/hello", json={
        "call": {"call_id": "call-shared-1"},
        "vars": {"userVariables": {"showcase_session_id": "sess-shared",
                                   "channel": "audio"}},
    }, auth=agent.get_basic_auth_credentials())
    assert resp.status_code == 200
    assert "sess-shared" in resp.text, "global_data.workshop_session_id missing"

    from models import Call
    import db
    s = db.SessionLocal()
    try:
        row = s.query(Call).filter_by(call_id="call-shared-1").one()
    finally:
        s.close()
    assert row.session_id == "sess-shared"
    assert row.experience == "workshop-hello"


def test_with_sid_stamped_does_not_mutate_original_request_data():
    """The rendered SWML/global_data downstream is built from the same
    request_data on_swml_request received; _with_sid_stamped must hand
    record_call_start a copy, never touch the caller's original dicts."""
    from experiences.workshop_steps._stamp import WorkshopStampMixin

    original = {
        "call": {"call_id": "call-w3"},
        "vars": {"userVariables": {"foo": "bar"}},
    }
    snapshot = {
        "call": {"call_id": "call-w3"},
        "vars": {"userVariables": {"foo": "bar"}},
    }

    stamped = WorkshopStampMixin._with_sid_stamped(original, "sess-immutable")

    assert original == snapshot, "original request_data must be untouched"
    assert stamped["vars"]["userVariables"]["showcase_session_id"] == "sess-immutable"
    assert "showcase_session_id" not in original["vars"]["userVariables"]


def test_workshop_agents_mounted(client):
    # The SDK serves SWML at the agent root; unauthenticated GET/POST should
    # NOT 404 (401/405/200 all prove the mount exists).
    for slug in ("hello", "tool", "skills", "complete"):
        resp = client.post(f"/agents/workshop/{slug}")
        assert resp.status_code != 404, slug


def test_workshop_agents_in_state(client):
    """The four selectable versions plus Complete Sigmond's channel variants.

    The variants are mounted agents but NOT workshop steps: the visitor still
    picks one of four versions, and `complete-video` / `complete-outbound` are
    the same Version 4 reached over a different channel. The /staging
    workshop's guide versions are mounted beside them the same way.
    """
    agents = client.app.state.workshop_agents
    assert set(agents) == {"hello", "tool", "skills", "complete",
                           "complete-video", "complete-outbound",
                           "staging-hello", "staging-tools", "staging-knowledge",
                           "staging-complete", "staging-complete-video",
                           "help", "help-video"}


def test_workshop_agent_names_are_experience_keys():
    """record_call_start() reads self.get_name() for the Call.experience
    column, so each ported agent's name must be workshop-<slug>, not the
    donor's generic name (e.g. "hello-agent")."""
    from experiences.workshop_steps import WORKSHOP_AGENTS

    expected = {
        "hello": "workshop-hello",
        "tool": "workshop-tool",
        "skills": "workshop-skills",
        "complete": "workshop-complete",
    }
    for slug, agent_cls in WORKSHOP_AGENTS:
        agent = agent_cls(route=f"/agents/workshop/{slug}")
        assert agent.get_name() == expected[slug]


def test_workshop_agents_go_through_showcase_setup():
    """showcase_setup() caps every demo call at MAX_CALL_SECONDS (300s) via
    the answer verb's max_duration, even if a browser tab disappears."""
    from experiences.workshop_steps import WORKSHOP_AGENTS

    for slug, agent_cls in WORKSHOP_AGENTS:
        agent = agent_cls(route=f"/agents/workshop/{slug}")
        swml = agent._render_swml()
        assert "max_duration" in swml and "300" in swml, slug


# --- Sigmond must look, not decline ----------------------------------------

def _swml_for(cls):
    import os
    os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
    return cls()._render_swml()


def test_video_sigmond_is_never_told_he_might_have_no_camera():
    """Asked "tell me what you see" on the finale's VIDEO call, Sigmond must
    look, not answer "I do not have eyes so I cannot see".

    A "Your Eyes" section shared by both channels would end with "On an
    audio-only phone call you have no camera, so say so." On the video agent
    that sentence is a licensed way to decline, sitting in the same paragraph
    as the instruction to look, and the model takes it.
    """
    from experiences.workshop_steps.step11_complete import CompleteVideoAgent
    swml = _swml_for(CompleteVideoAgent).lower()
    for escape in ("no camera", "cannot see", "can't see", "no eyes"):
        assert escape not in swml, (
            f"the video agent's prompt still contains {escape!r}, which is a "
            f"licensed way to refuse a question it can actually answer")


def test_video_sigmond_is_told_to_look_when_asked_what_he_sees():
    from experiences.workshop_steps.step11_complete import CompleteVideoAgent
    swml = _swml_for(CompleteVideoAgent).lower()
    assert "vision" in swml
    # The trigger vocabulary the visitor actually used, plus its neighbours.
    for phrase in ("what you see", "describe", "looking at"):
        assert phrase in swml, f"prompt never mentions {phrase!r} as a cue to look"


def test_audio_sigmond_still_says_he_cannot_see():
    """The other half of the split: on a phone call there IS no camera, and
    claiming otherwise would be the opposite bug."""
    from experiences.workshop_steps.step11_complete import CompleteAgent
    swml = _swml_for(CompleteAgent).lower()
    assert "vision" not in swml or "enable_vision" not in swml
    assert any(p in swml for p in ("no camera", "cannot see", "can't see"))
