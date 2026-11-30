"""Competitor alerts riding the sidecar SSE fan-out: text-driven detection
via the events sink, the coach's own `flag_competitor` tool merging into the
same alert, and per-call detector state living/dying with the call.

Reuses `_post_events` from tests/test_sidecar_events.py rather than the
`_auth`/`subscriber` sketch in the task brief: that sink authenticates
against `settings.postprompt_user`/`postprompt_password` (see
`routes/webhooks.py::_check_basic_auth`), not a `swml_auth_user` field the
brief guessed at, and `_post_events` already wires a subscriber queue onto a
real event loop and drains exactly the frames one batch of posts produced --
duplicating that here would just be a second, less-exercised copy of the
same plumbing.

The brief's example utterances name competitors ("Acme Cloud", "Northwind")
that are not in `experiences/sidecar/sample_data.COMPETITORS` (the real
default list is ACME, GLOBEX, INITECH, ...), so each test pins
`SIDECAR_COMPETITORS` via monkeypatch to get a deterministic, known name set
out of `default_competitors()` -- exercising the same env-var override path
`default_competitors()` already supports, not a test-only shortcut.

Fix round 1: dedupe now runs on receipt time (`time.time()`) on both the
text-detector path and the `flag_competitor` tool path, not the wire's own
`ts` -- the two paths cannot be assumed to share a clock. The `ts` values
still posted below are realistic wire payload content and end up on the
frame as `wire_ts`, but no longer drive dedupe or `at`.
"""
from tests.test_sidecar_events import _post_events


def test_utterance_with_competitor_broadcasts_alert(client, monkeypatch):
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Acme Cloud,Northwind")
    _post_events(client, "c1", {"type": "start"})
    frames = _post_events(client, "c1", {
        "type": "utterance", "role": "rep",
        "content": "we already run Acme Cloud for the desk",
        "utterance_id": "u1", "final": True, "ts": 5.0,
    })
    alerts = [f for f in frames if f["type"] == "competitor_alert"]
    assert len(alerts) == 1
    a = alerts[0]
    assert a["name"] == "Acme Cloud" and a["leg"] == "rep" and a["sources"] == ["local"]
    assert a["words_to_come"] == 3  # "for the desk"


def test_partial_then_final_emits_position_frame(client, monkeypatch):
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Acme Cloud")
    _post_events(client, "c2", {"type": "start"})
    frames1 = _post_events(client, "c2", {
        "type": "utterance", "role": "rep",
        "content": "running Acme Cloud for most",
        "utterance_id": "u1", "final": False, "ts": 1.0,
    })
    alert = [f for f in frames1 if f["type"] == "competitor_alert"][0]
    assert alert["words_to_come"] is None

    frames2 = _post_events(client, "c2", {
        "type": "utterance", "role": "rep",
        "content": "of the support desk",
        "utterance_id": "u1", "final": True, "ts": 1.5,
    })
    pos = [f for f in frames2 if f["type"] == "competitor_alert_position"]
    assert pos and pos[0]["name"] == "Acme Cloud" and pos[0]["words_to_come"] == 6


def test_flag_competitor_tool_merges_into_same_alert(client, monkeypatch):
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Northwind")
    _post_events(client, "c3", {"type": "start"})
    frames = _post_events(client, "c3", {
        "type": "utterance", "role": "rep", "content": "Northwind quoted us",
        "utterance_id": "u1", "final": True, "ts": 2.0,
    })
    alerts = [f for f in frames if f["type"] == "competitor_alert"]
    assert len(alerts) == 1 and alerts[0]["sources"] == ["local"]

    agent = client.app.state.agents["sidecar"]
    # `ts` here is realistic wire payload shape, not what dedupe uses (fix
    # round 1: both paths now dedupe on receipt time, so this call merges
    # into the alert above because it runs moments later in wall-clock
    # time, not because these two `ts` values happen to be 2s apart).
    agent._flag_competitor({"name": "Northwind"}, {"call_id": "c3", "ts": 4.0})

    st = client.app.state.sidecar_detectors["c3"]
    assert st["sink"].alerts[0].sources == ["local", "swaig"]


def test_flag_competitor_broadcasts_the_merged_alert(client, monkeypatch):
    """Fix round 3: the coach's tool path used to record and stay silent, so
    a merge (sources growing to ["local", "swaig"]) changed the sink with
    nothing on the wire to say so, and a name only the coach caught never
    reached the panel at all. Both posts and the tool call run inside ONE
    loop here because the tool path broadcasts through
    `loop.call_soon_threadsafe` now, exactly as the detector path does."""
    import asyncio
    import json

    from tests.test_sidecar_events import _auth_header

    monkeypatch.setenv("SIDECAR_COMPETITORS", "Northwind")

    async def _run():
        app = client.app
        app.state.sidecar_loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=64)
        app.state.sidecar_subscribers = {queue: None}
        for event in ({"type": "start"},
                      {"type": "utterance", "role": "rep",
                       "content": "Northwind quoted us", "utterance_id": "u1",
                       "final": True, "ts": 1.0}):
            client.post("/webhooks/sidecar/events",
                        json={"call_info": {"call_id": "c-merge"},
                              "sidecar_event": event},
                        headers=_auth_header())
        app.state.agents["sidecar"]._flag_competitor(
            {"name": "Northwind"}, {"call_id": "c-merge"})
        await asyncio.sleep(0)
        frames = []
        while not queue.empty():
            frames.append(json.loads(queue.get_nowait()))
        return frames

    alerts = [f for f in asyncio.run(_run()) if f["type"] == "competitor_alert"]
    assert len(alerts) == 2
    assert alerts[0]["sources"] == ["local"]
    # Same mention, re-sent with both sources. `at` is unchanged, which is
    # what lets the browser key the update onto the row already on screen.
    assert alerts[1]["sources"] == ["local", "swaig"]
    assert alerts[1]["name"] == "Northwind"
    assert alerts[1]["at"] == alerts[0]["at"]


def test_detector_and_tool_merge_despite_different_wire_clocks(client, monkeypatch):
    """Fix round 2 regression guard: the wire's own `ts` is call-relative
    (real relays send small numbers starting near 0, like the `ts: 1.0`
    below), while `flag_competitor` never receives a wire `ts` at all. Under
    the old (round-0) dedupe -- comparing the detector's wire `ts` against
    `raw.get("ts")` or, lacking one, `time.time()` -- a call-relative `at`
    of 1.0 and an epoch-scale `time.time()` are billions of seconds apart,
    so this would never merge. Fix round 1 made both paths dedupe on receipt
    time, which is what makes this pass.
    """
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Northwind")
    _post_events(client, "c9", {"type": "start"})
    _post_events(client, "c9", {
        "type": "utterance", "role": "rep", "content": "Northwind quoted us",
        "utterance_id": "u1", "final": True, "ts": 1.0,
    })

    agent = client.app.state.agents["sidecar"]
    agent._flag_competitor({"name": "Northwind"}, {"call_id": "c9"})  # no ts at all

    st = client.app.state.sidecar_detectors["c9"]
    assert len(st["sink"].alerts) == 1
    assert st["sink"].alerts[0].sources == ["local", "swaig"]


def test_flag_competitor_reads_nested_meta_data_call_id(client, monkeypatch):
    """SWAIG handlers commonly get the call id nested under `meta_data`
    (see experiences/concierge/agent.py, experiences/utility/agent.py) as
    well as flat under `call_id`; `_flag_competitor` must accept either."""
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Northwind")
    _post_events(client, "c10", {"type": "start"})

    agent = client.app.state.agents["sidecar"]
    result = agent._flag_competitor({"name": "Northwind"}, {"meta_data": {"call_id": "c10"}})

    assert result.response == "Flagged Northwind."
    st = client.app.state.sidecar_detectors["c10"]
    assert any(a.sources == ["swaig"] for a in st["sink"].alerts)


def test_detector_state_is_dropped_at_call_end(client, monkeypatch):
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Acme Cloud")
    _post_events(client, "c4", {"type": "start"})
    assert "c4" in client.app.state.sidecar_detectors
    _post_events(client, "c4", {"type": "stop"})
    assert "c4" not in client.app.state.sidecar_detectors


def test_detector_state_is_dropped_on_final_too(client, monkeypatch):
    """`stop` isn't the only end-of-call event the sink treats as terminal
    (see routes/sidecar_api.py::sidecar_events_sink's own DB handling of
    `stop`/`final`/`conversation_summary`); `_competitor_pass` must drop
    state on `final` even when no `stop` arrives."""
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Acme Cloud")
    _post_events(client, "c4b", {"type": "start"})
    assert "c4b" in client.app.state.sidecar_detectors
    _post_events(client, "c4b", {"type": "final"})
    assert "c4b" not in client.app.state.sidecar_detectors


def test_flag_competitor_for_unknown_call_creates_no_state(client, monkeypatch):
    """The tool path must never CREATE per-call state (fix round 1): a
    mention for a call_id the sink never tracked (already evicted, or a
    call the sink missed) is a no-op, not a fresh, orphaned entry."""
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Northwind")
    agent = client.app.state.agents["sidecar"]
    assert "ghost-call" not in client.app.state.sidecar_detectors
    result = agent._flag_competitor({"name": "Northwind"}, {"call_id": "ghost-call", "ts": 1.0})
    assert "ghost-call" not in client.app.state.sidecar_detectors
    assert result.response == "Noted."


def _post_raw_status(client, call_id, event):
    """Like `_post_events`, but returns the HTTP status code instead of
    captured frames -- self-contained in its own asyncio.run() the same way
    `_post_events` is, since mixing a bare `client.post()` with prior
    `_post_events()` calls in the same test closes out from under TestClient
    (the portal ends up bound to an already-closed loop)."""
    import asyncio

    from tests.test_sidecar_events import _auth_header

    async def _run():
        # Re-arm sidecar_loop on THIS call's loop: broadcast_event schedules
        # onto whatever loop app.state.sidecar_loop last pointed at, and a
        # prior _post_events() call already closed its own loop when its
        # asyncio.run() returned.
        client.app.state.sidecar_loop = asyncio.get_running_loop()
        client.app.state.sidecar_subscribers = {}
        return client.post(
            "/webhooks/sidecar/events", headers=_auth_header(),
            json={"call_info": {"call_id": call_id}, "sidecar_event": event},
        )

    return asyncio.run(_run()).status_code


def test_malformed_utterance_content_does_not_500_the_sink(client, monkeypatch):
    """A non-string `content` (odd relay payload) must not 500 the whole
    webhook -- that would also drop the trimmed utterance frame the panel
    renders, and any DB bookkeeping done earlier in the same request."""
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Acme Cloud")
    _post_events(client, "c5", {"type": "start"})
    status = _post_raw_status(client, "c5", {
        "type": "utterance", "role": "rep", "content": {"nested": 1},
        "utterance_id": "u1", "final": True, "ts": 1.0,
    })
    assert status == 200
    frames = _post_events(client, "c5", {
        "type": "utterance", "role": "rep", "content": "hi there",
        "utterance_id": "u2", "final": True, "ts": 2.0,
    })
    # The sink kept running after the malformed payload: a plain utterance
    # right after it still gets trimmed and broadcast normally.
    utterances = [f for f in frames if f["type"] == "utterance"]
    assert utterances and utterances[0]["content"] == "hi there"


def test_asr_hints_include_competitors():
    from experiences.sidecar.agent import SIDECAR_ASR_HINTS
    from experiences.sidecar.competitors import default_competitors
    for n in default_competitors():
        assert n in SIDECAR_ASR_HINTS
