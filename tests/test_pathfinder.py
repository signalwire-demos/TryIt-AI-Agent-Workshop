"""Pathfinder demo, ported from signalwire-demos/pathfinder.

Pathfinder is the portal's only agent that CALLS instead of answering: it
navigates a phone tree toward a goal and never speaks. Two things matter here.

1. The engine modules (nav_engine, goal_spec, verbal_policy, ids) are copied
   verbatim from upstream because they hold all the routing authority. The
   upstream assertion suite is ported alongside them, so a silent drift in
   copied code fails the build (test_upstream_engine_checks_all_pass).
2. Upstream targets signalwire-sdk 3.x, which the portal now runs too. The
   SWML tests below prove the port kept the properties the demo depends on:
   total silence and a code-only decision surface.
"""


def test_upstream_engine_checks_all_pass():
    # Upstream's own pure-function assertions, run against our copies.
    from tests import pathfinder_upstream_checks as checks
    passed, failures = checks.run()
    assert failures == [], f"engine drifted from upstream: {failures}"
    assert passed >= 75, f"expected the full upstream suite, ran {passed}"


def test_pathfinder_registry_entry(_app):
    from experiences.registry import get
    e = get("pathfinder")
    assert e["route"] == "/agents/pathfinder"
    assert e["agent_factory"] is not None
    assert e["tool_count"] == 9


def test_pathfinder_agent_registers(_app):
    assert "pathfinder" in _app.state.agents
    assert _app.state.agents["pathfinder"].route == "/agents/pathfinder"


def test_pathfinder_registers_all_nine_tools(_app):
    fns = _app.state.agents["pathfinder"]._tool_registry.get_all_functions()
    assert set(fns) == {
        "ivr_wait", "menu_complete", "press_digit", "select_option",
        "answer_verbally", "provide_field", "human_answered",
        "voicemail_detected", "dead_end",
    }


def test_pathfinder_swml_binds_the_agent_to_silence(_app):
    """The whole demo rests on the navigator never speaking. If the 1.1.0
    down-port dropped any of these params the agent would start talking to
    the phone tree, so they are asserted individually."""
    import json
    doc = json.loads(_app.state.agents["pathfinder"]._render_swml())
    ai = [v for v in doc["sections"]["main"] if "ai" in v][0]["ai"]
    params = ai["params"]
    assert "silent IVR navigator" in params["conscience"]
    assert params["wait_for_user"] is True
    assert params["attention_timeout"] == 0     # no platform re-prompt
    assert params["enable_barge"] is False
    assert params["interrupt_on_noise"] is False  # hold music is not a turn
    assert params["max_response_tokens"] == 64
    lang = ai["languages"][0]
    assert lang["speech_fillers"] == []
    assert lang["function_fillers"] == []


def test_pathfinder_model_cannot_navigate(_app):
    """PGI discipline: the model classifies, code routes. There is exactly one
    step and no next_step/change_context tool, so the model has no way to move
    itself through the tree."""
    import json
    doc = json.loads(_app.state.agents["pathfinder"]._render_swml())
    ai = [v for v in doc["sections"]["main"] if "ai" in v][0]["ai"]
    steps = ai["prompt"]["contexts"]["default"]["steps"]
    assert [s["name"] for s in steps] == ["navigate"]
    names = {f["function"] for f in ai["SWAIG"]["functions"]}
    assert not names & {"next_step", "change_context"}


def test_pathfinder_swml_has_max_duration_cap(_app):
    # showcase_setup() caps every agent at 300s; proves the mixin ran.
    assert "300" in _app.state.agents["pathfinder"]._render_swml()


def test_goal_lives_in_global_data_not_the_prompt(_app):
    """The goal is data, never prompt text — that is what makes the navigator
    reusable for any target without a prompt edit."""
    agent = _app.state.agents["pathfinder"]
    agent.store_goal("JOB-1", {"goal_label": "pharmacy department human"})
    captured = {}

    class _Sink:
        def set_global_data(self, data): captured.update(data)
        def add_hints(self, hints): pass

    agent._inject_goal({"job_id": "JOB-1"}, {}, {}, _Sink())
    assert captured["goal"]["goal_label"] == "pharmacy department human"
    assert captured["goal_source"] == "job"
    assert captured["nav"] == {"path": [], "visited": {}, "presses": 0}
    agent.remove_goal("JOB-1")


def test_every_tree_is_solvable_within_its_own_budget():
    """A tree with no reachable human, or one that needs more presses than the
    goal allows, would fail a run for reasons that have nothing to do with the
    navigator. Checked against the trees' own limits, not a hard-coded number."""
    from experiences.pathfinder.trees import TREES, shortest_path
    for key, tree in TREES.items():
        path = shortest_path(tree)
        assert path, f"{key}: no reachable human"
        limits = tree["goal"]["limits"]
        assert len(path) <= limits["max_presses"], (key, path, limits)
        assert len(path) <= limits["max_depth"], (key, path, limits)


def test_ivr_never_leaks_the_tree_to_the_navigator(_app):
    """The demo's whole claim is that the navigator has not seen the tree. If
    any menu text, digit map, or node name reached the navigator's SWML, it
    would be navigating a map instead of discovering one."""
    import json
    from experiences.pathfinder.trees import TREES
    swml = json.loads(_app.state.agents["pathfinder"]._render_swml())
    blob = json.dumps(swml)
    for key, tree in TREES.items():
        assert key not in blob or key == "default"
        for node_id, node in tree["nodes"].items():
            assert node["say"] not in blob, f"{key}/{node_id} leaked into navigator SWML"


def test_a_full_run_reaches_the_human_by_the_shortest_path(_app):
    """End to end with no call: the real navigator handlers drive the real
    phone tree handler, and only the model's classification is stood in for.
    Proves the scorer routes correctly, not just that it returns something."""
    from experiences.pathfinder import runlog
    from experiences.pathfinder.trees import TREES, get_tree, shortest_path
    from tests import pathfinder_sim as sim

    navigator = _app.state.agents["pathfinder"]
    ivr = _app.state.agents["pathfinder_ivr"]
    for key in TREES:
        runlog.reset()
        result = sim.run(navigator, ivr, key, job_id=f"RUN-{key}")
        assert result["outcome"] == "human_answered", (key, result["transcript"])
        assert result["pressed"] == shortest_path(get_tree(key)), (key, result["pressed"])


def test_a_run_records_a_breadcrumb_the_page_can_poll(_app, client):
    """The page has no WebRTC leg, so swml_user_event reaches nobody; the run
    log is the UI's only feed. It has to fill in from the same handler calls a
    live run makes."""
    from experiences.pathfinder import runlog
    from tests import pathfinder_sim as sim

    runlog.reset()
    sim.run(_app.state.agents["pathfinder"], _app.state.agents["pathfinder_ivr"],
            "pharmacy", job_id="RUN-poll")

    r = client.get("/api/pathfinder/run/RUN-poll")
    assert r.status_code == 200
    body = r.json()
    assert body["done"] is True
    assert body["outcome"] == "human_answered"
    kinds = [e["kind"] for e in body["events"]]
    assert kinds[-1] == "human_answered"
    assert "menu_complete" in kinds

    # `since` is what makes polling incremental rather than re-sending the run.
    tail = client.get(f"/api/pathfinder/run/RUN-poll?since={body['next_index']}")
    assert tail.json()["events"] == []


def test_unknown_run_is_a_404(client):
    assert client.get("/api/pathfinder/run/RUN-nope").status_code == 404


def test_run_requires_a_connected_space(client):
    r = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r.status_code == 403
    assert r.json()["detail"]["needs_connected"] is True


def test_pathfinder_is_not_browser_dialable(client):
    """A run is two machines on one call. A visitor leg would put a third party
    in the middle, so the dial-token path must stay closed for this key."""
    assert client.get("/api/token/pathfinder").status_code in (403, 503)


def test_trees_endpoint_hides_menu_text(client):
    """The page must not be able to render the tree before the navigator has
    heard it, or the demo looks scripted."""
    from experiences.pathfinder.trees import TREES
    body = client.get("/api/pathfinder/trees").json()
    blob = str(body)
    assert body["trees"] and body["default"] == "pharmacy"
    for tree in TREES.values():
        for node in tree["nodes"].values():
            assert node["say"] not in blob


def test_hosted_page_is_served(client):
    r = client.get("/apps/pathfinder/")
    assert r.status_code == 200
    assert "Pathfinder" in r.text


def test_experience_route_redirects_to_the_hosted_page(client):
    r = client.get("/experiences/pathfinder", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/apps/pathfinder/"


def test_page_does_not_try_to_dial(_app):
    """Unlike every other hosted app, this page must not open a WebRTC leg:
    it is a spectator, and a third party on the call would change the demo."""
    from pathlib import Path
    js = (Path(__file__).parent.parent / "web" / "apps" / "pathfinder" / "app.js").read_text()
    assert "/api/token/" not in js
    assert "SignalWire(" not in js
    assert "/api/pathfinder/run" in js


def test_unknown_job_falls_back_to_default_goal(_app):
    """Navigation config is not sensitive, so an expired or unknown job
    navigates with the default goal instead of failing closed — but the
    outcome is tagged so the orphan stays visible."""
    agent = _app.state.agents["pathfinder"]
    captured = {}

    class _Sink:
        def set_global_data(self, data): captured.update(data)
        def add_hints(self, hints): pass

    agent._inject_goal({"job_id": "JOB-NEVER-SEEN"}, {}, {}, _Sink())
    assert captured["goal_source"] == "default_unknown_job"
    assert captured["goal"]["goal_label"]


def test_dial_sends_a_from_address(monkeypatch):
    """Verified live 2026-07-27: /api/calling/calls 422s with
    missing_required_parameter unless `from` is present, and accepts the
    IVR's Call Fabric address as `to` once it is."""
    from routes import pathfinder_api

    sent = {}

    class _Resp:
        status_code = 200
        content = b"{}"
        def json(self): return {}

    def fake_post(url, json=None, auth=None, headers=None, timeout=None):
        sent["url"], sent["json"] = url, json
        return _Resp()

    monkeypatch.setattr(pathfinder_api.requests, "post", fake_post)
    creds = {"space": "x.signalwire.com", "project_id": "p", "token": "t"}
    pathfinder_api._dial(creds, "https://app/agents/pathfinder?job_id=J",
                         "/public/showcase-pathfinder_ivr?channel=audio")
    params = sent["json"]["params"]
    assert params["to"] == "/public/showcase-pathfinder_ivr?channel=audio"
    assert params["from"]


def test_ivr_wait_result_instructs_the_model_to_stop(_app):
    """Live finding 2026-07-27: with no response text the platform substitutes
    "The operation was a success.", which tells the model nothing, so it
    re-calls ivr_wait with identical args until server-side loop detection
    injects "You have already looked up this information..." into the
    conversation — which the model then reports as `heard`, poisoning the
    breadcrumb log and the menu assembly. The tool result must explicitly end
    the model's turn until new audio arrives."""
    fns = _app.state.agents["pathfinder"]._tool_registry.get_all_functions()
    result = fns["ivr_wait"].handler({"heard": "Welcome to the service."}, {})
    d = result.to_dict()
    assert d.get("response"), "ivr_wait must carry explicit response text"
    # Response text alone is not enough: told "don't repeat yourself", the
    # model fabricates new heard= values to justify another call (run 2,
    # RUN-6969289750f8: 40 ivr_wait calls, 15 real ASR turns). Only the
    # platform-level wait_for_user action removes the generation pass the
    # model fabricates in.
    assert {"wait_for_user": True} in d.get("action", []), \
        "ivr_wait must end the model's turn with a wait_for_user action"


def test_ivr_greeting_rides_in_the_prompt(_app):
    """Live finding 2026-07-27 (runs 1 and 3): the model does not see
    global_data.current_say at call start, so it invents a greeting —
    "Welcome to the automated system, please enter your phone number" on a
    tree whose script has no phone gate at all. The opening announcement must
    be baked into the prompt text the SWML renders with."""
    agent = _app.state.agents["pathfinder_ivr"]
    captured = {}

    class _Sink:
        def set_global_data(self, data): captured["gd"] = data
        def set_prompt_text(self, text): captured["prompt"] = text

    agent._inject_tree({"tree": "pharmacy"}, {}, {}, _Sink())
    assert "Thank you for calling Northside Health" in captured.get("prompt", "")
    assert captured["gd"]["current_say"].startswith("Thank you for calling")


def test_rejected_human_claim_does_not_end_the_run(_app):
    """Live finding 2026-07-27 (RUN-0fc2bc47f521): the model called
    human_answered on "You have reached billing." — a recorded greeting the
    handler correctly rejected — but the run log flipped its outcome on the
    event kind alone, so the page showed REACHED A HUMAN while the call kept
    navigating. Only a result that actually ends the call (hangup/transfer)
    may set the outcome."""
    from experiences.pathfinder import runlog

    runlog.reset()
    runlog.start("RUN-reject", "pharmacy", "a human in the pharmacy department")
    fns = _app.state.agents["pathfinder"]._tool_registry.get_all_functions()
    raw = {"global_data": {"job_id": "RUN-reject",
                           "goal": {"goal_label": "pharmacy"},
                           "nav": {"path": [], "visited": {}, "presses": 0}}}
    fns["human_answered"].handler({"greeting": "You have reached billing."}, raw)

    state = runlog.get("RUN-reject")
    assert state["events"], "the attempt itself must still be visible"
    assert state["outcome"] == "", "a rejected claim must not end the run"
    assert state["done"] is False


def test_postprompt_closes_a_run_the_handlers_never_finished(client):
    """Live finding 2026-07-27 (RUN-b50543165677): a call can die without any
    terminal handler firing (far-leg hangup, platform timeout), leaving the
    page saying NAVIGATING forever. The navigator's post-prompt webhook is the
    one signal that always arrives at the end, so it closes any still-open
    run. A run the handlers DID finish keeps its real outcome."""
    from experiences.pathfinder import runlog

    runlog.reset()
    runlog.start("RUN-orphan", "pharmacy", "a human in the pharmacy department")
    resp = client.post("/webhooks/postprompt", auth=("pp", "pppw"), json={
        "call_id": "call-pf-orphan",
        "call_info": {"global_data": {"job_id": "RUN-orphan"}},
        "post_prompt_data": {"summary": "call ended"},
    })
    assert resp.status_code == 200
    state = runlog.get("RUN-orphan")
    assert state["done"] is True
    assert state["outcome"] == "call_ended"

    # A finished run is not overwritten.
    runlog.start("RUN-won", "pharmacy", "a human in the pharmacy department")
    runlog.record("RUN-won", "human_answered", terminal=True)
    client.post("/webhooks/postprompt", auth=("pp", "pppw"), json={
        "call_id": "call-pf-won",
        "call_info": {"global_data": {"job_id": "RUN-won"}},
        "post_prompt_data": {"summary": "done"},
    })
    assert runlog.get("RUN-won")["outcome"] == "human_answered"


def test_press_digit_rejects_bare_menu_shards(_app):
    """Live finding 2026-07-27 (runs 4/5): the platform commits a user turn
    per ASR final, so "For billing and insurance, press 1." arrives as two
    turns and the model classifies the bare "Press one." shard as a single
    instruction, pressing into the wrong branch mid-menu. A legitimate
    standalone instruction states a purpose; a bare digit shard never does."""
    fns = _app.state.agents["pathfinder"]._tool_registry.get_all_functions()
    handler = fns["press_digit"].handler
    raw = {"global_data": {"job_id": "", "goal": {}, "nav": {"path": [], "visited": {}, "presses": 0}}}

    def sent_digits(d):
        return "send_digits" in str(d.get("action", []))

    for shard in ("Press one.", "One.", "Press eight.", "Press pound."):
        d = handler({"digits": "1", "instruction_heard": shard}, raw).to_dict()
        assert not sent_digits(d), f"pressed on bare shard {shard!r}"
        assert "fragment" in d["response"].lower()

    # Purposeful instructions still press.
    for legit in ("Press 1 to continue.", "Press pound to connect to an agent."):
        d = handler({"digits": "1", "instruction_heard": legit}, raw).to_dict()
        assert sent_digits(d), f"refused legitimate instruction {legit!r}"


def test_ivr_re_reads_slowly_enough_to_stay_intelligible(_app):
    """Live finding 2026-07-27 (run 6): at the platform-default 5s attention
    timeout the tree re-reads its menu every 5 seconds, overlapping the
    navigator's own turn processing — the navigator then hears interleaved
    shards of two readings ("Thank you for calling Northside Home. Recorded
    for quality assurance.") and assembles a garbled menu. Re-reads must be
    far enough apart that each arrives as one clean utterance."""
    import json
    doc = json.loads(_app.state.agents["pathfinder_ivr"]._render_swml())
    ai = [v for v in doc["sections"]["main"] if "ai" in v][0]["ai"]
    assert ai["params"]["attention_timeout"] == 20000


def _connect(client, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})


def _patch_successful_run(monkeypatch):
    """Fakes the two things start_run touches on SignalWire (provisioning +
    the REST dial) so a run "succeeds" with no network call. Returns a dict
    that records the query ensure_handler was called with for each key."""
    from routes import pathfinder_api
    from swx import provision

    calls = {}

    def fake_ensure_handler(creds, key, settings, query=None):
        calls[key] = query
        return {"resource_id": f"res-{key}", "address_id": f"addr-{key}",
                "address": f"/public/showcase-{key}"}

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure_handler)
    monkeypatch.setattr(pathfinder_api, "_dial",
                        lambda *a, **kw: {"id": "call-1"})
    return calls


def test_run_hits_the_rate_limiter_only_after_a_successful_dial(client, monkeypatch):
    """CRITICAL fix: check() alone (routes/pathfinder_api.py before this fix)
    never records a hit, so the limiter was a no-op and no run ever counted
    against quota. A run must both check AND hit, exactly like /api/token."""
    _connect(client, monkeypatch)
    _patch_successful_run(monkeypatch)
    client.app.state.settings.token_ip_rate_limit = 1

    r1 = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r1.status_code == 200

    r2 = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r2.status_code == 429


def test_run_does_not_burn_quota_on_a_failed_dial(client, monkeypatch):
    """Mirrors /api/token: only a successful dial counts, so a rejected run
    never strands a visitor's quota on a SignalWire-side failure."""
    from routes import pathfinder_api
    from swx import provision

    _connect(client, monkeypatch)
    monkeypatch.setattr(provision, "ensure_handler",
                        lambda creds, key, settings, query=None: {
                            "resource_id": "r", "address_id": "a",
                            "address": "/public/showcase-pathfinder_ivr"})
    monkeypatch.setattr(pathfinder_api, "_dial",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    client.app.state.settings.token_ip_rate_limit = 1

    r1 = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r1.status_code == 502

    _patch_successful_run(monkeypatch)
    r2 = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r2.status_code == 200


def test_run_provisions_the_ivr_with_the_selected_tree(client, monkeypatch):
    """CRITICAL fix: ensure_handler built the IVR's target_url with no query,
    so PathfinderIvrAgent._inject_tree always fell back to the default tree —
    the visitor's picker choice never reached the call."""
    _connect(client, monkeypatch)
    calls = _patch_successful_run(monkeypatch)

    r = client.post("/api/pathfinder/run", json={"tree": "pharmacy"})
    assert r.status_code == 200
    assert calls["pathfinder_ivr"] == "tree=pharmacy"


def test_ensure_handler_appends_query_to_the_target_url(monkeypatch):
    """Unit-level check of the actual URL-building code (not the route-level
    mock above): `query` must land in the SWML webhook's target_url itself."""
    from swx import provision

    captured = {}

    class _FakeClient:
        pass

    def fake_ensure_with_client(client, name, target_url, prefer_video,
                                allow_repoint=True):
        captured["target_url"] = target_url
        return {"resource_id": "r", "address_id": "a", "address": "/public/x"}

    monkeypatch.setattr(provision, "client_for", lambda creds: _FakeClient())
    monkeypatch.setattr(provision, "_ensure_handler_with_client", fake_ensure_with_client)

    class _Settings:
        app_url = "https://app.example.com"
        swml_auth_user = "u"
        swml_auth_password = "p"
        # ensure_handler passes this down as allow_repoint: a process on an
        # ephemeral origin may not steal an existing shared handler.
        stable_public_host = True

    provision.ensure_handler({"space": "x", "project_id": "p", "token": "t"},
                             "pathfinder_ivr", _Settings(), query="tree=pharmacy")
    assert captured["target_url"].endswith("/agents/pathfinder_ivr?tree=pharmacy")


def test_provide_field_digits_are_masked_in_the_runlog():
    """IMPORTANT fix: provide_field's digits ARE the on-file value (account
    number, etc.), and the run log is served verbatim by the unauthenticated
    GET /api/pathfinder/run/{job_id}. Latent today (no shipped tree has
    fields) but must never leak once one does."""
    from experiences.pathfinder import runlog
    from experiences.pathfinder.agent import PathfinderAgent
    from experiences.pathfinder.tools import _send_digits_swml
    from signalwire import SwaigFunctionResult

    runlog.reset()
    runlog.start("RUN-mask", "pharmacy", "a human in the pharmacy department")

    def stub_handler(args, raw_data):
        return SwaigFunctionResult("ok").execute_swml(_send_digits_swml("445566"))

    wrapped = PathfinderAgent._wrap_for_runlog("provide_field", stub_handler)
    wrapped({"field_label": "account number"}, {"global_data": {"job_id": "RUN-mask"}})

    state = runlog.get("RUN-mask")
    event = state["events"][0]
    assert event["digits"] == "•" * 6
    assert "445566" not in str(state)
