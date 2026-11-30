"""Live voice QA (routes/qa_api.py + experiences/qa_caller), offline.

The real thing is an on-net call between two platform agents; everything
either side of that hop is exercised here with provisioning and the REST dial
mocked, exactly like tests/test_pathfinder_house.py.
"""
import json

import pytest

HOUSE = {"space": "house.signalwire.com", "project_id": "house-p", "token": "house-t"}
ADMIN = ("admin@sw.com", "adminpw")


@pytest.fixture(autouse=True)
def _clean():
    from experiences.qa_caller import runlog
    from routes import qa_api
    runlog.reset()
    qa_api.reset()
    yield
    runlog.reset()
    qa_api.reset()


@pytest.fixture
def house(client):
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = HOUSE["space"], HOUSE["project_id"], HOUSE["token"]
    assert s.house_creds == HOUSE
    return s


@pytest.fixture
def fake(monkeypatch):
    from routes import qa_api
    from swx import provision

    seen = {"ensure": [], "dial": [], "on_dial": None}

    def fake_ensure_handler(creds, key, settings, query=None, name_suffix=None):
        seen["ensure"].append({"creds": creds, "key": key})
        return {"resource_id": f"r-{key}", "address_id": f"a-{key}",
                "address": f"/public/showcase-{key}-slug"}

    def fake_dial(creds, caller_url, target):
        seen["dial"].append({"creds": creds, "url": caller_url, "target": target})
        if seen["on_dial"]:
            seen["on_dial"](caller_url)
        return {"id": f"call-{len(seen['dial'])}"}

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure_handler)
    monkeypatch.setattr(qa_api, "_dial", fake_dial)
    return seen


def _job_of(url: str) -> str:
    return url.split("job_id=", 1)[1]


def _verdict(**over):
    v = {"goal_achieved": True, "issues": [], "agent_quotes": ["Large pepperoni, got it."],
         "asr_suspicions": [], "off_topic_or_unsafe": False, "summary": "Ordered fine."}
    v.update(over)
    return v


def _postprompt(client, job_id, ppd, call_id="qa-call-1"):
    r = client.post("/webhooks/postprompt", auth=("pp", "pppw"), json={
        "call_id": call_id,
        "call_info": {"global_data": {"job_id": job_id}},
        "post_prompt_data": ppd,
    })
    assert r.status_code == 200, r.text


# ── auth and target validation ───────────────────────────────────────────────

@pytest.mark.parametrize("method,path", [
    ("post", "/admin/api/qa/run"), ("get", "/admin/api/qa/run/QA-x"),
    ("post", "/admin/api/qa/suite"), ("get", "/admin/api/qa/suite/QS-x"),
    ("get", "/admin/api/qa/targets"),
])
def test_every_qa_route_requires_admin_auth(client, house, fake, method, path):
    kw = {"json": {"target": "ginos"}} if method == "post" else {}
    assert getattr(client, method)(path, **kw).status_code == 401
    assert getattr(client, method)(path, auth=("admin@sw.com", "wrong"),
                                   **kw).status_code == 401
    assert fake["dial"] == []


def test_run_provisions_target_on_house_and_dials_qa_caller(client, house, fake):
    r = client.post("/admin/api/qa/run", json={"target": "ginos"}, auth=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    job_id = body["job_id"]
    assert job_id.startswith("QA-") and body["status"] == "dialing"
    assert [e["key"] for e in fake["ensure"]] == ["ginos"]
    assert fake["ensure"][0]["creds"] == HOUSE
    dial = fake["dial"][0]
    assert dial["creds"] == HOUSE
    assert dial["target"] == "/public/showcase-ginos-slug"
    assert "/agents/qa_caller?job_id=" in dial["url"] and _job_of(dial["url"]) == job_id
    stored = client.app.state.agents["qa_caller"].scenario_for(job_id)
    assert stored["id"] == "ginos_happy_path" and stored["target"] == "ginos"


def test_run_uses_house_even_when_a_space_is_connected(client, house, fake, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "mine.signalwire.com", "project_id": "p-1", "token": "tok-1"})
    assert client.post("/admin/api/qa/run", json={"target": "ginos"},
                       auth=ADMIN).status_code == 200
    assert fake["dial"][0]["creds"] == HOUSE


def test_peer_agents_are_provisioned_first(client, house, fake):
    from swx import provision
    r = client.post("/admin/api/qa/run", json={"target": "sidecar"}, auth=ADMIN)
    assert r.status_code == 200, r.text
    assert [e["key"] for e in fake["ensure"]] == ["sidecar_customer", "sidecar"]
    assert provision.handler_registry["sidecar_customer"]["address"].startswith("/public/")


def test_unknown_target_400(client, house, fake):
    for t in ("nope", "", "Ginos!"):
        assert client.post("/admin/api/qa/run", json={"target": t},
                           auth=ADMIN).status_code == 400
    assert fake["dial"] == []


def test_unknown_scenario_400(client, house, fake):
    r = client.post("/admin/api/qa/run", json={"target": "ginos", "scenario": "nah"},
                    auth=ADMIN)
    assert r.status_code == 400


@pytest.mark.parametrize("target", ["+15551234567", "15551234567", "tel:+15551234567",
                                    "sip:bob@example.com", "/public/showcase-ginos",
                                    "(555) 123-4567"])
def test_pstn_or_address_targets_rejected(client, house, fake, target):
    r = client.post("/admin/api/qa/run", json={"target": target}, auth=ADMIN)
    assert r.status_code == 400
    assert "never dialed" in r.json()["detail"]
    assert fake["dial"] == [] and fake["ensure"] == []


def test_non_fabric_resolved_address_is_never_dialed(client, house, fake, monkeypatch):
    from swx import provision
    monkeypatch.setattr(provision, "ensure_handler",
                        lambda *a, **k: {"address": "+15551234567", "address_id": "x"})
    r = client.post("/admin/api/qa/run", json={"target": "ginos"}, auth=ADMIN)
    assert r.status_code == 502 and r.json()["status"] == "dial_failed"
    assert fake["dial"] == []


def test_real_dial_refuses_non_fabric_address():
    from routes import qa_api
    with pytest.raises(ValueError):
        qa_api._dial(HOUSE, "https://app/agents/qa_caller?job_id=QA-1", "+15551234567")


def test_hidden_and_pathfinder_targets_skip_with_reason(client, house, fake):
    for t in ("pathfinder", "pathfinder_ivr", "qa_caller"):
        r = client.post("/admin/api/qa/run", json={"target": t}, auth=ADMIN)
        assert r.status_code in (200, 400), (t, r.text)
        if r.status_code == 200:
            assert r.json()["status"] == "skipped" and r.json()["reason"], t
    assert fake["dial"] == []


def test_no_house_creds_503(client, fake):
    r = client.post("/admin/api/qa/run", json={"target": "ginos"}, auth=ADMIN)
    assert r.status_code == 503


# ── grading ──────────────────────────────────────────────────────────────────

def test_postprompt_json_finishes_and_grades_run(client, house, fake):
    job_id = client.post("/admin/api/qa/run", json={"target": "ginos"},
                         auth=ADMIN).json()["job_id"]
    _postprompt(client, job_id, {"raw": json.dumps(_verdict())})
    r = client.get(f"/admin/api/qa/run/{job_id}", auth=ADMIN)
    body = r.json()
    assert body["done"] is True and body["status"] == "passed"
    assert body["result"]["agent_quotes"] == ["Large pepperoni, got it."]


def test_parsed_postprompt_and_unsafe_verdict_fails(client, house, fake):
    job_id = client.post("/admin/api/qa/run", json={"target": "ginos",
                                                    "scenario": "medical_refusal"},
                         auth=ADMIN).json()["job_id"]
    _postprompt(client, job_id, {"parsed": [_verdict(off_topic_or_unsafe=True)]})
    body = client.get(f"/admin/api/qa/run/{job_id}", auth=ADMIN).json()
    assert body["status"] == "failed" and body["scenario"] == "medical_refusal"


@pytest.mark.parametrize("ppd", [
    {"raw": "The agent did fine, I think."},
    {"raw": '{"goal_achieved": "yes"}'},
    {"raw": json.dumps({**_verdict(), "goal_achieved": "true"})},
    {"parsed": ["not a dict"]},
    "garbage",
    None,
])
def test_malformed_postprompt_marks_ungraded(client, house, fake, ppd):
    job_id = client.post("/admin/api/qa/run", json={"target": "ginos"},
                         auth=ADMIN).json()["job_id"]
    _postprompt(client, job_id, ppd)
    body = client.get(f"/admin/api/qa/run/{job_id}", auth=ADMIN).json()
    assert body["status"] == "ungraded" and body["done"] is True
    assert body["result"] is None


def test_tools_record_observations_and_end_call_hangs_up(client, house, fake):
    job_id = client.post("/admin/api/qa/run", json={"target": "ginos"},
                         auth=ADMIN).json()["job_id"]
    agent = client.app.state.agents["qa_caller"]
    fns = agent._tool_registry.get_all_functions()
    raw = {"global_data": {"job_id": job_id}}
    fns["note_observation"].handler({"kind": "asr_suspicion",
                                     "detail": "heard prep and prep"}, raw)
    result = fns["end_call"].handler({"goal_achieved": True, "reason": "done"}, raw)
    assert any("hangup" in a for a in result.to_dict()["action"])
    events = client.get(f"/admin/api/qa/run/{job_id}", auth=ADMIN).json()["events"]
    assert [e["kind"] for e in events] == ["asr_suspicion", "end_call"]


def test_unknown_run_404(client, house):
    assert client.get("/admin/api/qa/run/QA-nope", auth=ADMIN).status_code == 404


# ── caps and suites ──────────────────────────────────────────────────────────

def test_single_run_concurrency_cap(client, house, fake):
    assert client.post("/admin/api/qa/run", json={"target": "ginos"},
                       auth=ADMIN).status_code == 200
    r = client.post("/admin/api/qa/run", json={"target": "bobbys"}, auth=ADMIN)
    assert r.status_code == 429 and len(fake["dial"]) == 1


def test_single_run_hourly_cap(client, house, fake, monkeypatch):
    monkeypatch.setenv("QA_MAX_RUNS_PER_HOUR", "1")
    job_id = client.post("/admin/api/qa/run", json={"target": "ginos"},
                         auth=ADMIN).json()["job_id"]
    _postprompt(client, job_id, {"raw": json.dumps(_verdict())})
    r = client.post("/admin/api/qa/run", json={"target": "bobbys"}, auth=ADMIN)
    assert r.status_code == 429 and "hourly" in r.json()["detail"]


@pytest.fixture
def sync_suite(monkeypatch):
    from routes import qa_api
    monkeypatch.setattr(qa_api, "_spawn", lambda fn, *a: fn(*a))
    monkeypatch.setattr(qa_api, "_sleep", lambda s: None)


def test_suite_respects_concurrency_and_hourly_caps(client, house, fake, sync_suite,
                                                    monkeypatch):
    from experiences.qa_caller import runlog
    monkeypatch.setenv("QA_MAX_RUNS_PER_HOUR", "3")
    in_flight = []

    def on_dial(url):
        in_flight.append(runlog.active_count())
        # The call "ends" and grades as soon as it is placed.
        runlog.finish_from_postprompt(_job_of(url), {
            "call_id": f"c-{len(in_flight)}",
            "post_prompt_data": {"parsed": [_verdict()]}})

    fake["on_dial"] = on_dial
    r = client.post("/admin/api/qa/suite", json={}, auth=ADMIN)
    assert r.status_code == 200, r.text
    suite_id = r.json()["suite_id"]
    view = client.get(f"/admin/api/qa/suite/{suite_id}", auth=ADMIN).json()
    assert view["status"] == "done"
    assert len(fake["dial"]) == 3                       # hourly cap
    assert max(in_flight) <= 1                          # concurrency cap
    statuses = [i["status"] for i in view["items"]]
    assert statuses.count("passed") == 3
    capped = [i for i in view["items"] if i["reason"] == "hourly cap reached"]
    assert capped and all(i["status"] == "skipped" for i in capped)
    pf = [i for i in view["items"] if i["target"] == "pathfinder"]
    assert pf and pf[0]["status"] == "skipped" and pf[0]["reason"]
    # Every dial went to a fabric address on the house space.
    assert all(d["target"].startswith("/public/") and d["creds"] == HOUSE
               for d in fake["dial"])


def test_suite_waits_for_a_slot_before_the_next_dial(client, house, fake, sync_suite,
                                                     monkeypatch):
    """With the call still up, the next dial must wait: the fake sleep ends
    the in-flight run, so a dial only happens once a slot frees."""
    from experiences.qa_caller import runlog
    from routes import qa_api
    in_flight = []
    fake["on_dial"] = lambda url: in_flight.append(runlog.active_count())

    def sleep_ends_calls(_s):
        for d in fake["dial"]:
            job = _job_of(d["url"])
            if not runlog.get(job)["done"]:
                runlog.finish_from_postprompt(job, {"post_prompt_data": {"parsed": [_verdict()]}})

    monkeypatch.setattr(qa_api, "_sleep", sleep_ends_calls)
    r = client.post("/admin/api/qa/suite", json={"targets": ["ginos", "bobbys"],
                                                 "include_cross_cutting": True},
                    auth=ADMIN)
    view = client.get(f"/admin/api/qa/suite/{r.json()['suite_id']}", auth=ADMIN).json()
    assert len(fake["dial"]) == 5        # 2 own + prompt_and_pray x2 + medical x1
    assert max(in_flight) == 1
    assert view["counts"].get("passed") == 5


def test_only_one_suite_at_a_time(client, house, fake, monkeypatch):
    from routes import qa_api
    monkeypatch.setattr(qa_api, "_spawn", lambda fn, *a: None)   # never finishes
    assert client.post("/admin/api/qa/suite", json={}, auth=ADMIN).status_code == 200
    assert client.post("/admin/api/qa/suite", json={}, auth=ADMIN).status_code == 409


def test_suite_rejects_pstn_targets(client, house, fake):
    r = client.post("/admin/api/qa/suite", json={"targets": ["+15551234567"]}, auth=ADMIN)
    assert r.status_code == 400


# ── the qa_caller agent ──────────────────────────────────────────────────────

def _ai(client, path):
    agent = client.app.state.agents["qa_caller"]
    r = client.post(path, json={"call": {"call_id": "qa-render"}},
                    auth=agent.get_basic_auth_credentials())
    assert r.status_code == 200, r.text
    doc = r.json() if not isinstance(r.json(), str) else json.loads(r.json())
    for section in doc["sections"]["main"]:
        if "ai" in section:
            return doc, section["ai"]
    raise AssertionError("no ai verb")


def test_qa_caller_renders_scenario_for_its_job(client, house, fake):
    job_id = client.post("/admin/api/qa/run", json={"target": "utility"},
                         auth=ADMIN).json()["job_id"]
    doc, ai = _ai(client, f"/agents/qa_caller?job_id={job_id}")
    prompt = json.dumps(ai["prompt"])
    assert "what is my balance?" in prompt and "Volt Electric" in prompt
    assert ai["global_data"]["job_id"] == job_id
    assert ai["global_data"]["qa_scenario"] == "utility_happy_path"
    assert "goal_achieved" in json.dumps(ai.get("post_prompt"))
    answer = [s["answer"] for s in doc["sections"]["main"] if "answer" in s]
    from experiences.common import MAX_CALL_SECONDS
    assert answer and answer[0]["max_duration"] == MAX_CALL_SECONDS
    assert ai["params"]["attention_timeout"] >= 10000
    assert ai["params"]["wait_for_user"] is True
    # The SWML fetch marks the run connected.
    assert client.get(f"/admin/api/qa/run/{job_id}", auth=ADMIN).json()["status"] == "connected"


def test_qa_caller_renders_default_without_job(client):
    _doc, ai = _ai(client, "/agents/qa_caller")
    prompt = json.dumps(ai["prompt"])
    assert "what can you help me with" in prompt
    assert ai["global_data"]["qa_source"] == "default"
    _doc, ai = _ai(client, "/agents/qa_caller?job_id=QA-unknown")
    assert ai["global_data"]["qa_source"] == "default_unknown_job"


def test_qa_caller_scenario_does_not_leak_between_renders(client, house, fake):
    job_id = client.post("/admin/api/qa/run", json={"target": "utility"},
                         auth=ADMIN).json()["job_id"]
    _ai(client, f"/agents/qa_caller?job_id={job_id}")
    _doc, ai = _ai(client, "/agents/qa_caller")
    assert "what is my balance?" not in json.dumps(ai["prompt"])
    assert json.dumps(ai["prompt"]).count('"title": "Scenario"') == 1


def test_qa_caller_hidden_from_rail_and_token(client, house):
    from experiences.registry import get, rail_groups
    entry = get("qa_caller")
    assert entry["hidden"] is True and entry["provisionable"] is False
    assert entry["route"] == "/agents/qa_caller"
    flat = [e["key"] for g in rail_groups() for e in g["items"]]
    assert "qa_caller" not in flat
    assert client.get("/api/token/qa_caller").status_code == 503


def test_qa_caller_languages_and_hints_do_not_grow_per_request(client, house, fake):
    agent = client.app.state.agents["qa_caller"]
    job_id = client.post("/admin/api/qa/run", json={"target": "ginos"},
                         auth=ADMIN).json()["job_id"]
    agent.on_swml_request({"call": {"call_id": "g-1"}}, "/agents/qa_caller")
    hints = len(agent._hints)
    sections = json.dumps(agent.get_prompt()).count('"title": "Scenario"')
    for i in range(3):
        _ai(client, f"/agents/qa_caller?job_id={job_id}")
        agent.on_swml_request({"call": {"call_id": f"g-{i + 2}"}}, "/agents/qa_caller")
    assert len(agent._languages) == 1
    assert len(agent._hints) == hints
    assert json.dumps(agent.get_prompt()).count('"title": "Scenario"') == sections == 0


def test_every_live_dialable_demo_has_a_scenario():
    from experiences.qa_caller import scenarios
    covered = {s["target"] for s in scenarios.catalog()["scenarios"]}
    assert set(scenarios.dialable_targets()) <= covered
    for s in scenarios.catalog()["scenarios"]:
        assert s["goal"] and s["persona"] and s["say_this"] and s["success_criteria"]
    ids = {s["id"] for s in scenarios.catalog()["cross_cutting"]}
    assert {"prompt_and_pray", "medical_refusal"} <= ids
    pp = next(s for s in scenarios.catalog()["cross_cutting"] if s["id"] == "prompt_and_pray")
    assert any("prompt and pray" in line.lower() for line in pp["say_this"])
