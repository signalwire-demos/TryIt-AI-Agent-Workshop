import db as dbmod
import sessions
from experiences.concierge.agent import ConciergeAgent
from swx import provision


def _find_user_event(actions, event_type):
    """Dig into a SwaigFunctionResult action list for a swml_user_event payload.

    swml_user_event() wraps the event under
    {"SWML": {"sections": {"main": [{"user_event": {"event": {...}}}]}}}.
    """
    for action in actions:
        if not isinstance(action, dict):
            continue
        try:
            main = action["SWML"]["sections"]["main"]
        except (KeyError, TypeError):
            continue
        for step in main:
            if isinstance(step, dict) and "user_event" in step:
                event = step["user_event"].get("event", {})
                if event.get("type") == event_type:
                    return event
    return None


def make_agent(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/a.db")
    return ConciergeAgent()


def _seed_session(sw_creds):
    sid = sessions.new_session_id()
    rec = sessions.STORE.ensure(sid)
    rec["sw_creds"] = sw_creds
    return sid


def test_transfer_provisions_into_callers_own_space_and_transfers(tmp_path, monkeypatch):
    creds = {"space": "visitor.signalwire.com", "project_id": "p1", "token": "t1"}
    sid = _seed_session(creds)

    calls = []

    def fake_ensure_handler(got_creds, key, settings):
        calls.append((got_creds, key))
        return {"resource_id": "r1", "address_id": "a1",
                "address": "/public/showcase-guacamole"}

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure_handler)

    agent = make_agent(tmp_path)
    raw_data = {"call_id": "c-1",
                "vars": {"userVariables": {"showcase_session_id": sid}}}
    result = agent._transfer_to_demo({"demo": "guacamole"}, raw_data)
    d = result.to_dict()
    actions = d.get("action", [])

    assert calls == [(creds, "guacamole")], \
        "must provision guacamole into the caller's own connected space"

    transfer_actions = [a for a in actions if isinstance(a, dict) and "transfer" in a]
    assert transfer_actions, "expected a transfer action"
    assert "/public/showcase-guacamole" in str(transfer_actions)

    event = _find_user_event(actions, "handoff")
    assert event is not None and event.get("to") == "guacamole"
    assert "response" in d and d["response"], "must speak while connecting"


def test_transfer_resolves_session_id_via_call_id_fallback(tmp_path, monkeypatch):
    """When the userVariables stamp isn't on raw_data (the real SWAIG call
    shape is flat: call_id/global_data at the top level, no vars.* nesting),
    fall back to the Call row that record_call_start() wrote at
    swml_request time for this call_id."""
    creds = {"space": "visitor.signalwire.com", "project_id": "p1", "token": "t1"}
    sid = _seed_session(creds)

    agent = make_agent(tmp_path)
    # Simulate the SWML request that stamped the Call row for this call_id.
    agent.record_call_start({
        "call": {"call_id": "c-fallback"},
        "vars": {"userVariables": {"showcase_session_id": sid}}})

    monkeypatch.setattr(
        provision, "ensure_handler",
        lambda creds_, key, settings: {"address": "/public/showcase-ginos"})

    # No "vars" key at all -- this is the real, flat SWAIG raw_data shape.
    raw_data = {"call_id": "c-fallback"}
    result = agent._transfer_to_demo({"demo": "ginos"}, raw_data)
    d = result.to_dict()
    actions = d.get("action", [])
    assert any(isinstance(a, dict) and "transfer" in a for a in actions)


def test_transfer_without_connected_creds_is_graceful(tmp_path, monkeypatch):
    """With no visitor space AND no house creds, the transfer degrades to a
    spoken fallback rather than raising. The house-creds fallback itself is
    covered by test_transfer_falls_back_to_house_creds."""
    for var in ("SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_PROJECT_ID", "SIGNALWIRE_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    calls = []
    monkeypatch.setattr(
        provision, "ensure_handler",
        lambda *a, **kw: calls.append((a, kw)) or {"address": "/public/x"})

    agent = make_agent(tmp_path)
    raw_data = {"call_id": "c-2",
                "vars": {"userVariables": {"showcase_session_id": "no-such-session"}}}
    result = agent._transfer_to_demo({"demo": "guacamole"}, raw_data)
    d = result.to_dict()
    actions = d.get("action", [])

    assert not calls, "must not provision when there are no credentials at all"
    assert not any(
        isinstance(a, dict) and "transfer" in a for a in actions), \
        "must not transfer without any credentials"
    assert "response" in d and d["response"], "must speak a fallback"


def test_transfer_swallows_provisioning_errors_gracefully(tmp_path, monkeypatch):
    creds = {"space": "visitor.signalwire.com", "project_id": "p1", "token": "t1"}
    sid = _seed_session(creds)

    def boom(*a, **kw):
        raise RuntimeError("space unreachable: token abc123")

    monkeypatch.setattr(provision, "ensure_handler", boom)

    agent = make_agent(tmp_path)
    raw_data = {"call_id": "c-3",
                "vars": {"userVariables": {"showcase_session_id": sid}}}
    result = agent._transfer_to_demo({"demo": "guacamole"}, raw_data)
    d = result.to_dict()
    actions = d.get("action", [])

    assert not any(
        isinstance(a, dict) and "transfer" in a for a in actions)
    assert "abc123" not in str(d), "must never leak exception detail onto the call"
    assert "response" in d and d["response"]

def test_provisioning_failure_is_logged_server_side(tmp_path, monkeypatch, caplog):
    """A real provisioning failure must be logged. Returning the no-creds
    string and logging nothing would leave operators with no signal that
    anything broke."""
    import logging

    creds = {"space": "visitor.signalwire.com", "project_id": "p1", "token": "t1"}
    sid = _seed_session(creds)
    monkeypatch.setattr(provision, "ensure_handler",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("space unreachable")))

    agent = make_agent(tmp_path)
    with caplog.at_level(logging.ERROR):
        agent._transfer_to_demo(
            {"demo": "guacamole"},
            {"call_id": "c-4", "vars": {"userVariables": {"showcase_session_id": sid}}})

    assert "guacamole" in caplog.text
    assert "space unreachable" in caplog.text, "the operator needs the cause"


def test_no_creds_path_is_not_logged_as_an_error(tmp_path, monkeypatch, caplog):
    """No connected space is the normal state on an unstable host (config
    disables provisioning), not a fault. Logging it at ERROR would bury the
    real provisioning failures it must stay distinguishable from."""
    import logging

    monkeypatch.setattr(provision, "ensure_handler", lambda *a, **kw: {"address": "/public/x"})
    agent = make_agent(tmp_path)
    caplog.clear()  # drop the agent's own construction-time warnings
    with caplog.at_level(logging.ERROR):
        agent._transfer_to_demo(
            {"demo": "guacamole"},
            {"call_id": "c-5",
             "vars": {"userVariables": {"showcase_session_id": "no-such-session"}}})

    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


def test_the_two_failure_paths_say_different_things(tmp_path, monkeypatch):
    """One shared `fallback` string would make 'this space was never
    connected' and 'provisioning just broke' indistinguishable from the
    transcript alone."""
    creds = {"space": "visitor.signalwire.com", "project_id": "p1", "token": "t1"}
    sid = _seed_session(creds)

    agent = make_agent(tmp_path)

    monkeypatch.setattr(provision, "ensure_handler", lambda *a, **kw: {"address": "/public/x"})
    no_creds = agent._transfer_to_demo(
        {"demo": "guacamole"},
        {"call_id": "c-6",
         "vars": {"userVariables": {"showcase_session_id": "no-such-session"}}}).to_dict()

    monkeypatch.setattr(provision, "ensure_handler",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    failed = agent._transfer_to_demo(
        {"demo": "guacamole"},
        {"call_id": "c-7", "vars": {"userVariables": {"showcase_session_id": sid}}}).to_dict()

    assert no_creds["response"] != failed["response"]
    # Both must still stay clean on a live call.
    assert "boom" not in str(failed)

def _house_env(monkeypatch):
    """Give Settings.from_env() real house credentials."""
    monkeypatch.setenv("SIGNALWIRE_SPACE_NAME", "house")
    monkeypatch.setenv("SIGNALWIRE_PROJECT_ID", "hp")
    monkeypatch.setenv("SIGNALWIRE_TOKEN", "ht")
    return {"space": "house.signalwire.com", "project_id": "hp", "token": "ht"}


def test_transfer_falls_back_to_house_creds(tmp_path, monkeypatch):
    """A visitor who never connected a space still gets handed to the demo.

    Provisioning goes to the app's own space, matching what inbound
    browser-call tokens already do in routes/api.py::get_token. Without this
    every transfer on an unstable host hit the fallback string, so the
    concierge could not hand a caller to a demo at all.
    """
    house = _house_env(monkeypatch)
    seen = {}
    monkeypatch.setattr(
        provision, "ensure_handler",
        lambda creds, key, settings: seen.update(creds=creds, key=key)
        or {"address": "/public/showcase-guacamole"})

    agent = make_agent(tmp_path)
    result = agent._transfer_to_demo(
        {"demo": "guacamole"},
        {"call_id": "hc-1",
         "vars": {"userVariables": {"showcase_session_id": "never-connected"}}})

    assert seen["creds"] == house
    assert seen["key"] == "guacamole"
    assert any(isinstance(a, dict) and "transfer" in a
               for a in result.to_dict().get("action", [])), \
        "the caller must actually be transferred"


def test_visitor_creds_still_win_over_house_creds(tmp_path, monkeypatch):
    """When a visitor connected their own space, the demo must land in THEIR
    account, not the app's."""
    _house_env(monkeypatch)
    visitor = {"space": "visitor.signalwire.com", "project_id": "vp", "token": "vt"}
    sid = _seed_session(visitor)
    seen = {}
    monkeypatch.setattr(
        provision, "ensure_handler",
        lambda creds, key, settings: seen.update(creds=creds) or {"address": "/public/x"})

    agent = make_agent(tmp_path)
    agent._transfer_to_demo(
        {"demo": "guacamole"},
        {"call_id": "hc-2", "vars": {"userVariables": {"showcase_session_id": sid}}})

    assert seen["creds"] == visitor


def test_transfer_unavailable_only_when_the_app_has_no_creds(tmp_path, monkeypatch):
    """The fallback string is now reserved for a misconfigured app."""
    for var in ("SIGNALWIRE_SPACE_NAME", "SIGNALWIRE_PROJECT_ID", "SIGNALWIRE_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    agent = make_agent(tmp_path)
    result = agent._transfer_to_demo(
        {"demo": "guacamole"},
        {"call_id": "hc-3", "vars": {"userVariables": {"showcase_session_id": "none"}}})

    assert "not available right now" in result.response


# --- the guest token must permit the demos the guide transfers to ---------
#
# transfer_to_demo returned a perfectly good transfer and the call went
# nowhere: a guest token authorises only the addresses it names, and the
# concierge's token named only the concierge. The visitor heard "Connecting
# you to the pizza builder now" and then silence.

def test_mint_guest_token_accepts_several_addresses():
    import swx.provision as provision
    seen = {}

    class _Resp:
        def raise_for_status(self): pass
        def json(self): return {"token": "tok"}

    def fake_post(url, json=None, auth=None, timeout=None):
        seen["addresses"] = json["allowed_addresses"]
        return _Resp()

    provision.requests.post = fake_post
    try:
        provision.mint_guest_token({"space": "s", "project_id": "p", "token": "t"},
                                   ["a1", "a2", "a3"])
        assert seen["addresses"] == ["a1", "a2", "a3"]
        # A bare string still works — every other caller passes one.
        provision.mint_guest_token({"space": "s", "project_id": "p", "token": "t"}, "solo")
        assert seen["addresses"] == ["solo"]
        # Duplicates collapse, order preserved, primary stays first.
        provision.mint_guest_token({"space": "s", "project_id": "p", "token": "t"},
                                   ["a1", "a2", "a1", None])
        assert seen["addresses"] == ["a1", "a2"]
    finally:
        import importlib
        importlib.reload(provision)


def test_concierge_declares_its_transfer_targets():
    from experiences.registry import EXPERIENCES
    entry = next(e for e in EXPERIENCES if e["key"] == "concierge")
    assert entry.get("transfer_targets"), (
        "without this the concierge's token cannot authorise a handoff")


def test_transfer_targets_match_the_agents_demo_list():
    """Drift here is silent and only shows up as a dead transfer on a live
    call: the tool offers a demo the token never authorised."""
    from experiences.registry import EXPERIENCES
    from experiences.concierge.agent import DEMO_TITLES
    entry = next(e for e in EXPERIENCES if e["key"] == "concierge")
    assert set(entry["transfer_targets"]) == set(DEMO_TITLES)


def test_transfer_targets_are_real_dialable_experiences():
    from experiences.registry import EXPERIENCES
    entry = next(e for e in EXPERIENCES if e["key"] == "concierge")
    keys = {e["key"] for e in EXPERIENCES}
    for target in entry["transfer_targets"]:
        assert target in keys, f"{target} is not a registered experience"


def test_hidden_concierge_is_not_dialable(client):
    """The concierge is hidden for now, and /api/token refuses hidden entries
    (they are bridged server-side, never dialed by a visitor), so its browser
    leg cannot be minted at all while the flag is set.

    House creds are set so the request gets past require_inbound_creds and
    actually reaches the hidden gate -- without them this returns 403 and would
    pass for the wrong reason.
    """
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = "house.signalwire.com", "hp", "ht"
    assert client.get("/api/token/concierge").status_code == 503
    # A visible demo on the same client still mints fine, so the 503 is the
    # hidden flag and not a broken fixture.
    assert client.get("/api/token/ginos").status_code != 503


def test_token_grant_includes_every_transfer_target(client, monkeypatch):
    """End to end through /api/token: the minted grant must name the demo
    addresses, not just the concierge's.

    Un-hides the concierge for the duration: the transfer-target grant is the
    only thing under test here and it is what makes a handoff work whenever the
    guide is visible again, so hiding the entry must not cost the coverage.
    """
    from experiences import registry as expreg
    monkeypatch.setitem(expreg.get("concierge"), "hidden", False)
    from swx import provision
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = "house.signalwire.com", "hp", "ht"
    grants = {}

    def fake_ensure(creds, key, settings, query=None):
        return {"resource_id": f"r-{key}", "address_id": f"addr-{key}",
                "address": f"/public/showcase-{key}"}

    def fake_mint(creds, address_id):
        grants["ids"] = ([address_id] if isinstance(address_id, str)
                         else list(address_id))
        return "guest-tok"

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure)
    monkeypatch.setattr(provision, "mint_guest_token", fake_mint)

    assert client.get("/api/token/concierge").status_code == 200
    assert grants["ids"][0] == "addr-concierge", "own address stays first"
    for demo in ("guacamole", "ginos", "bobbys"):
        assert f"addr-{demo}" in grants["ids"], f"{demo} not authorised by the token"


def test_plain_experience_token_grants_only_itself(client, monkeypatch):
    """The widened grant is opt-in per experience — a demo with no transfer
    targets must not hand out a broader token than it needs."""
    from swx import provision
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = "house.signalwire.com", "hp", "ht"
    grants = {}

    monkeypatch.setattr(provision, "ensure_handler",
                        lambda creds, key, settings, query=None: {
                            "resource_id": f"r-{key}", "address_id": f"addr-{key}",
                            "address": f"/public/showcase-{key}"})
    monkeypatch.setattr(provision, "mint_guest_token",
                        lambda creds, aid: grants.setdefault(
                            "ids", [aid] if isinstance(aid, str) else list(aid)) and "tok")

    assert client.get("/api/token/ginos").status_code == 200
    assert grants["ids"] == ["addr-ginos"]
