"""M9 (Task 9): Live Wire event bus + per-session SSE feed.

Covers: BUS emit/drain round-trip with session filtering (no cross-talk
between two sessions), the session_for_project extraction shared between
webhooks._session_for_payload and the live-events resolver, and the SSE
endpoint replaying a buffered event to the right session only.
"""
import asyncio

import db as dbmod
from models import ConnectedSpace


def test_bus_emit_drain_round_trip():
    from workshop.live_events import LiveEventBus

    bus = LiveEventBus()
    bus.emit("ai", "greeting", {"content": "hi there"}, session_id="sess-A")
    evs, cursor = bus.drain(0, session_id="sess-A")
    assert len(evs) == 1
    assert evs[0]["source"] == "ai"
    assert evs[0]["session_id"] == "sess-A"
    assert cursor == bus.version

    # Nothing new since the returned cursor.
    evs2, _ = bus.drain(cursor, session_id="sess-A")
    assert evs2 == []


def test_bus_drain_has_no_cross_session_leak():
    from workshop.live_events import LiveEventBus

    bus = LiveEventBus()
    bus.emit("ai", "greeting", {"content": "for A"}, session_id="sess-A")
    bus.emit("swaig", "tell_joke", {"result": "for B"}, session_id="sess-B")

    evs_a, _ = bus.drain(0, session_id="sess-A")
    evs_b, _ = bus.drain(0, session_id="sess-B")

    assert len(evs_a) == 1 and len(evs_b) == 1
    assert all(e["session_id"] == "sess-A" for e in evs_a)
    assert all(e["session_id"] == "sess-B" for e in evs_b)
    assert evs_a[0]["session_id"] != evs_b[0]["session_id"]


def test_bus_drain_unfiltered_sees_everything():
    from workshop.live_events import LiveEventBus

    bus = LiveEventBus()
    bus.emit("ai", "greeting", {"content": "x"}, session_id="sess-A")
    bus.emit("swaig", "tell_joke", {"result": "y"}, session_id="sess-B")

    evs, _ = bus.drain(0, session_id=None)
    assert len(evs) == 2


def test_set_session_resolver_used_when_no_explicit_or_payload_sid():
    from workshop import live_events

    calls = []

    def resolver(call_info):
        calls.append(call_info)
        return "resolved-sess"

    live_events.set_session_resolver(resolver)
    try:
        bus = live_events.LiveEventBus()
        bus.emit("ai", "debug", {"call_info": {"project_id": "proj-1"}})
        evs, _ = bus.drain(0, session_id="resolved-sess")
        assert len(evs) == 1
        assert calls and calls[0] == {"project_id": "proj-1"}
    finally:
        live_events.set_session_resolver(None)


def test_session_for_project_helper_matches_most_recent_connected_space(_app):
    from routes.webhooks import session_for_project

    s = dbmod.SessionLocal()
    try:
        s.add(ConnectedSpace(project_id="proj-live", session_id="sess-old", space_name="demo"))
        s.commit()
        s.add(ConnectedSpace(project_id="proj-live", session_id="sess-new", space_name="demo"))
        s.commit()
    finally:
        s.close()

    assert session_for_project("proj-live") == "sess-new"
    assert session_for_project("proj-missing") is None
    assert session_for_project(None) is None


def test_session_for_payload_still_falls_back_via_shared_helper(_app):
    """Extracting session_for_project must not change _session_for_payload's
    observable behavior for its own project_id fallback path."""
    from routes.webhooks import _session_for_payload

    s = dbmod.SessionLocal()
    try:
        s.add(ConnectedSpace(project_id="proj-pp", session_id="sess-pp", space_name="demo"))
        s.commit()
    finally:
        s.close()

    sid = _session_for_payload({"call_info": {"project_id": "proj-pp"}})
    assert sid == "sess-pp"


def test_live_events_stream_is_event_stream_and_replays_buffered_event(_app):
    """Same approach test_sidecar_events.py uses for its forever-running SSE
    generator: call the route coroutine directly with a minimal ASGI Request
    instead of going through TestClient (which drains streaming responses to
    completion and would hang on ours)."""
    from starlette.requests import Request
    from workshop import live_events
    from routes.workshop_api import live_events_stream

    live_events.BUS.emit("ai", "greeting", {"content": "hello A"}, session_id="sess-A")
    live_events.BUS.emit("swaig", "tell_joke", {"result": "for B"}, session_id="sess-B")

    async def _run():
        scope = {
            "type": "http", "method": "GET", "path": "/api/live-events",
            "headers": [], "app": _app, "query_string": b"",
            "client": ("test", 0), "server": ("test", 80),
            "state": {"session_id": "sess-A"},
        }

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        request = Request(scope, receive=receive)
        response = await live_events_stream(request)
        assert response.media_type == "text/event-stream"
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        chunk = await response.body_iterator.__anext__()
        if isinstance(chunk, bytes):
            chunk = chunk.decode()
        assert chunk.startswith("event: hello")  # stream-liveness frame first
        chunk = await response.body_iterator.__anext__()
        if isinstance(chunk, bytes):
            chunk = chunk.decode()
        assert "hello A" in chunk
        assert "for B" not in chunk
        await response.body_iterator.aclose()

    asyncio.run(_run())


def test_swaig_dispatch_emits_live_event(client, monkeypatch):
    """Any tool executed on any workshop step agent lands in the live bus
    with its arguments and result, correlated to the calling session —
    step08/10 included, not just the finale's bespoke emits."""
    from workshop import live_events
    import experiences.workshop_steps._weather as weather

    monkeypatch.setattr(weather, "fetch_weather", lambda city: f"Sunny in {city}.")
    agent = client.app.state.workshop_agents["tool"]
    before = live_events.BUS.version
    agent.on_function_call("get_weather", {"city": "Chicago"},
                           {"global_data": {"workshop_session_id": "sess-fn"}})
    evs = live_events.BUS.since(before, session_id="sess-fn")
    assert len(evs) == 1
    e = evs[0]
    assert e["source"] == "swaig"
    assert e["type"] == "function:get_weather"
    assert "Chicago" in e["summary"]           # arguments made it in
    assert "Sunny in Chicago" in e["summary"]  # spoken result made it in


def test_summarize_keeps_long_arguments_and_result():
    from workshop.live_events import _summarize

    long = "x" * 150
    s = _summarize("function:get_weather",
                   {"function": "get_weather", "arguments": '{"city":"' + long + '"}',
                    "result": long})
    # arguments/result now allowed up to 200 chars, not clipped at 60
    assert "x" * 120 in s


def test_live_events_poll_endpoint_session_scoped(client):
    """Polling fallback for proxies that buffer SSE (trycloudflare et al):
    same public-field reduction and session scoping as the stream."""
    from workshop import live_events

    sid = client.get("/").cookies.get("__Host-sw_session") or client.cookies.get("__Host-sw_session")
    live_events.BUS.emit("swaig", "function:get_weather",
                         {"function": "get_weather", "arguments": '{"city": "Oslo"}',
                          "result": "Cold."}, session_id=sid)
    live_events.BUS.emit("swaig", "function:get_weather",
                         {"function": "get_weather", "arguments": '{"city": "X"}',
                          "result": "other session"}, session_id="someone-else")
    r = client.get("/api/live-events/poll?since=0")
    assert r.status_code == 200
    body = r.json()
    evs = body["events"]
    assert any("Oslo" in e["summary"] for e in evs)
    assert not any("other session" in e["summary"] for e in evs)
    # Exact set, deliberately: this pin is what stops the raw debug payload
    # from ever being widened onto this unauthenticated endpoint. `caption` is
    # server-built conversation text (see tests/test_call_captions.py), not
    # payload passthrough.
    assert set(evs[0].keys()) == {"seq", "ts", "source", "type", "summary", "caption"}
    assert body["cursor"] >= evs[-1]["seq"]
    # cursor advances: nothing new when polled again from there
    r2 = client.get(f"/api/live-events/poll?since={body['cursor']}")
    assert r2.json()["events"] == []
