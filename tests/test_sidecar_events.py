import asyncio
import base64

import db as dbmod
from models import Call


def _auth_header(user="pp", password="pppw"):
    creds = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {creds}"}


def test_sink_requires_auth(client):
    resp = client.post("/webhooks/sidecar/events", json={"call_info": {"call_id": "x"}})
    assert resp.status_code == 401


def test_sink_rejects_bad_credentials(client):
    resp = client.post(
        "/webhooks/sidecar/events",
        json={"call_info": {"call_id": "x"}},
        headers=_auth_header(password="wrong"),
    )
    assert resp.status_code == 401


def test_sidecar_sink_malformed_json_is_400(client):
    resp = client.post(
        "/webhooks/sidecar/events",
        content=b"not json",
        headers={"Content-Type": "application/json", **_auth_header()},
    )
    assert resp.status_code == 400


def test_sink_start_creates_call_row(client):
    resp = client.post(
        "/webhooks/sidecar/events",
        json={
            "call_info": {"call_id": "sc-evt-1"},
            "sidecar_event": {"type": "start", "model": "gpt-4o-mini"},
        },
        headers=_auth_header(),
    )
    assert resp.status_code == 200
    s = dbmod.SessionLocal()
    try:
        call = s.query(Call).filter_by(call_id="sc-evt-1").one()
        assert call.experience == "sidecar"
        assert call.ended_at is None
    finally:
        s.close()


def test_sink_stop_closes_call_row(client):
    client.post(
        "/webhooks/sidecar/events",
        json={"call_info": {"call_id": "sc-evt-2"}, "sidecar_event": {"type": "start"}},
        headers=_auth_header(),
    )
    resp = client.post(
        "/webhooks/sidecar/events",
        json={"call_info": {"call_id": "sc-evt-2"}, "sidecar_event": {"type": "stop", "stop_reason": "hangup"}},
        headers=_auth_header(),
    )
    assert resp.status_code == 200
    s = dbmod.SessionLocal()
    try:
        call = s.query(Call).filter_by(call_id="sc-evt-2").one()
        assert call.ended_at is not None
    finally:
        s.close()


def test_sink_final_sets_summary_and_ends_call(client):
    client.post(
        "/webhooks/sidecar/events",
        json={"call_info": {"call_id": "sc-evt-3"}, "sidecar_event": {"type": "start"}},
        headers=_auth_header(),
    )
    resp = client.post(
        "/webhooks/sidecar/events",
        json={
            "call_info": {"call_id": "sc-evt-3"},
            "sidecar_event": {"type": "final", "summary": "Rep handled ACME objection well.", "duration_ms": 4200},
        },
        headers=_auth_header(),
    )
    assert resp.status_code == 200
    s = dbmod.SessionLocal()
    try:
        call = s.query(Call).filter_by(call_id="sc-evt-3").one()
        assert call.ended_at is not None
        assert call.summary == "Rep handled ACME objection well."
    finally:
        s.close()


def test_sink_final_without_summary_still_ends_call_without_error(client):
    client.post(
        "/webhooks/sidecar/events",
        json={"call_info": {"call_id": "sc-evt-4"}, "sidecar_event": {"type": "start"}},
        headers=_auth_header(),
    )
    resp = client.post(
        "/webhooks/sidecar/events",
        json={"call_info": {"call_id": "sc-evt-4"}, "sidecar_event": {"type": "final"}},
        headers=_auth_header(),
    )
    assert resp.status_code == 200
    s = dbmod.SessionLocal()
    try:
        call = s.query(Call).filter_by(call_id="sc-evt-4").one()
        assert call.ended_at is not None
        assert call.summary is None
    finally:
        s.close()


def test_trim_event_reduces_to_expected_fields():
    from routes.sidecar_api import _trim_event
    trimmed = _trim_event("sc-1", "insight", {
        "type": "insight",
        "raw": "Anchor on TCO, not seat cost.",
        "tick_id": 7,
        "channel_data": {"call_id": "sc-1"},
    })
    assert trimmed["call_id"] == "sc-1"
    assert trimmed["type"] == "insight"
    assert trimmed["content"] == "Anchor on TCO, not seat cost."
    assert "tick_id" not in trimmed
    assert "channel_data" not in trimmed
    assert trimmed["ts"]


def test_trim_event_reads_utterance_role_and_content():
    from routes.sidecar_api import _trim_event
    trimmed = _trim_event("sc-1", "transcribe.utterance", {
        "type": "transcribe.utterance",
        "utterance": {"role": "customer", "content": "We already use ACME."},
    })
    assert trimmed["role"] == "customer"
    assert trimmed["content"] == "We already use ACME."


def test_trim_event_reads_tool_call_name_and_args():
    from routes.sidecar_api import _trim_event
    trimmed = _trim_event("sc-1", "tool_call", {
        "type": "tool_call",
        "name": "lookup_competitor",
        "arguments": {"competitor": "ACME"},
    })
    assert trimmed["name"] == "lookup_competitor"
    assert trimmed["args"] == {"competitor": "ACME"}


def test_broadcast_event_delivers_to_subscriber_queue():
    """Direct function-level test of the fan-out helper (no real event loop
    thread-hop needed here since we run it inside the running test loop)."""
    from routes.sidecar_api import broadcast_event

    class FakeApp:
        class state:
            pass

    async def _run():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=64)
        app = FakeApp()
        app.state.sidecar_loop = loop
        app.state.sidecar_subscribers = {queue: None}

        broadcast_event(app, {"call_id": "sc-1", "type": "insight", "content": "hi"})
        # call_soon_threadsafe schedules onto this same loop; yield once so
        # the scheduled callback runs before we read the queue.
        await asyncio.sleep(0)
        payload = await asyncio.wait_for(queue.get(), timeout=1)
        assert "sc-1" in payload
        assert "insight" in payload

    asyncio.run(_run())


def test_broadcast_event_noop_without_subscribers():
    from routes.sidecar_api import broadcast_event

    class FakeApp:
        class state:
            pass

    app = FakeApp()
    app.state.sidecar_subscribers = {}
    app.state.sidecar_loop = None
    # Must not raise even though nothing is subscribed / no loop captured yet.
    broadcast_event(app, {"call_id": "sc-1", "type": "insight"})


def test_frames_route_to_matching_session_only():
    """Only the subscriber whose recorded session matches the frame's
    resolved session should receive it; other sessions stay silent."""
    from routes.sidecar_api import broadcast_event, _session_for_call

    s = dbmod.SessionLocal()
    try:
        s.add(Call(call_id="c-1", session_id="sess-A", experience="sidecar"))
        s.commit()
    finally:
        s.close()

    class FakeApp:
        class state:
            pass

    async def _run():
        loop = asyncio.get_running_loop()
        qa: asyncio.Queue = asyncio.Queue(maxsize=64)
        qb: asyncio.Queue = asyncio.Queue(maxsize=64)
        app = FakeApp()
        app.state.sidecar_loop = loop
        app.state.sidecar_subscribers = {qa: "sess-A", qb: "sess-B"}

        session_id = _session_for_call(app, "c-1")
        assert session_id == "sess-A"
        broadcast_event(app, {"call_id": "c-1", "type": "insight"}, session_id)
        await asyncio.sleep(0)

        payload = await asyncio.wait_for(qa.get(), timeout=1)
        assert "c-1" in payload
        assert qb.empty()

    asyncio.run(_run())


def test_unattributable_frames_broadcast():
    """A frame that can't be attributed to a session (unknown call_id) goes
    to every subscriber -- the fallback that keeps the demo alive."""
    from routes.sidecar_api import broadcast_event, _session_for_call

    class FakeApp:
        class state:
            pass

    async def _run():
        loop = asyncio.get_running_loop()
        qa: asyncio.Queue = asyncio.Queue(maxsize=64)
        qb: asyncio.Queue = asyncio.Queue(maxsize=64)
        app = FakeApp()
        app.state.sidecar_loop = loop
        app.state.sidecar_subscribers = {qa: "sess-A", qb: "sess-B"}

        session_id = _session_for_call(app, "c-unknown")
        assert session_id is None
        broadcast_event(app, {"call_id": "c-unknown", "type": "insight"}, session_id)
        await asyncio.sleep(0)

        payload_a = await asyncio.wait_for(qa.get(), timeout=1)
        payload_b = await asyncio.wait_for(qb.get(), timeout=1)
        assert "c-unknown" in payload_a
        assert "c-unknown" in payload_b

    asyncio.run(_run())


def test_call_session_cache_used():
    """Once resolved, a call's session is cached -- the Call row can be
    deleted and the frame still routes correctly on the next event."""
    from routes.sidecar_api import broadcast_event, _session_for_call

    s = dbmod.SessionLocal()
    try:
        s.add(Call(call_id="c-2", session_id="sess-A", experience="sidecar"))
        s.commit()
    finally:
        s.close()

    class FakeApp:
        class state:
            pass

    async def _run():
        loop = asyncio.get_running_loop()
        qa: asyncio.Queue = asyncio.Queue(maxsize=64)
        qb: asyncio.Queue = asyncio.Queue(maxsize=64)
        app = FakeApp()
        app.state.sidecar_loop = loop
        app.state.sidecar_subscribers = {qa: "sess-A", qb: "sess-B"}

        first = _session_for_call(app, "c-2")
        assert first == "sess-A"

        s2 = dbmod.SessionLocal()
        try:
            s2.query(Call).filter_by(call_id="c-2").delete()
            s2.commit()
        finally:
            s2.close()

        second = _session_for_call(app, "c-2")
        assert second == "sess-A"

        broadcast_event(app, {"call_id": "c-2", "type": "insight"}, second)
        await asyncio.sleep(0)
        payload = await asyncio.wait_for(qa.get(), timeout=1)
        assert "c-2" in payload
        assert qb.empty()

    asyncio.run(_run())


def test_stream_endpoint_is_event_stream_and_sends_first_frame(_app):
    """Starlette's TestClient drains a streamed ASGI response fully before
    handing control back to sync test code, so it can't exercise an endpoint
    whose generator runs forever (ours does, by design, until disconnect).
    Call the route coroutine directly instead: a real Request over a minimal
    ASGI scope, reading only the first chunk off body_iterator."""
    from starlette.requests import Request
    from routes.sidecar_api import sidecar_stream

    async def _run():
        scope = {
            "type": "http", "method": "GET", "path": "/api/sidecar/stream",
            "headers": [], "app": _app, "query_string": b"",
            "client": ("test", 0), "server": ("test", 80),
        }

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        request = Request(scope, receive=receive)
        response = await sidecar_stream(request)
        assert response.media_type == "text/event-stream"
        first_chunk = await response.body_iterator.__anext__()
        if isinstance(first_chunk, bytes):
            first_chunk = first_chunk.decode()
        assert "connected" in first_chunk
        await response.body_iterator.aclose()

    asyncio.run(_run())


def test_extract_event_envelope_key_form():
    """Live-verified 2026-07-21: the relay posts {call_info, <event_name>: {...}}
    envelopes with no `type` field."""
    from routes.sidecar_api import _extract_event
    t, ev = _extract_event({
        "call_info": {"call_id": "sc-9"},
        "insight": {"content": "Lead with the migration credit."},
    })
    assert t == "insight" and ev["content"] == "Lead with the migration credit."
    t2, ev2 = _extract_event({"call_info": {}, "insight": "plain string form"})
    assert t2 == "insight" and ev2["content"] == "plain string form"


def test_trimmed_frame_types_match_what_the_panel_renders():
    """The sink and the panel agree on type names, or the coach stays dark.

    web/sidecar/app.js::handleFrame keys on exactly three type strings. The
    sink derives `type` from the envelope KEY (_extract_event), so a relay that
    renames an event, or a rename on the renderer side, produces frames that
    arrive intact, pass every trim assertion above, and then get silently
    dropped by handleFrame -- a panel that stays empty while the call works
    perfectly, with nothing logged anywhere. Verified end to end against a
    running server 2026-08-06: insight, utterance and tool_result all arrive
    with these names and render.
    """
    import pathlib
    from routes.sidecar_api import _extract_event, _trim_event

    app_js = (pathlib.Path(__file__).resolve().parent.parent
              / "web" / "sidecar" / "app.js").read_text()

    envelopes = {
        "insight": {"call_info": {"call_id": "c1"},
                    "insight": {"content": "Anchor on total cost of ownership."}},
        "utterance": {"call_info": {"call_id": "c1"},
                      "utterance": {"role": "customer", "content": "ACME is cheaper."}},
        "tool_result": {"call_info": {"call_id": "c1"},
                        "tool_result": {"name": "lookup_competitor",
                                        "args": {"competitor": "ACME"},
                                        "content": "We win 68% head-to-head."}},
    }
    for expected_type, payload in envelopes.items():
        evt_type, event = _extract_event(payload)
        assert evt_type == expected_type, (
            f"sink parsed {expected_type!r} envelope as {evt_type!r}")
        frame = _trim_event("c1", evt_type, event)
        assert frame["type"] == expected_type
        assert f"'{expected_type}'" in app_js, (
            f"the panel does not handle a {expected_type!r} frame, so the sink "
            "emits a type nothing renders")

    # The two frames that carry the renderer's required fields must keep them.
    _, ev = _extract_event(envelopes["utterance"])
    utt = _trim_event("c1", "utterance", ev)
    assert utt.get("role") and utt.get("content"), "bubble needs role + content"
    _, ev = _extract_event(envelopes["tool_result"])
    tool = _trim_event("c1", "tool_result", ev)
    assert tool.get("name") and tool.get("content"), "context card needs name + content"
    # The panel only renders context cards for these tool names.
    assert "lookup_competitor" in app_js and "get_account_status" in app_js


# ------------------------------------------------------ connect-time opener

def _post_events(client, call_id, event, times=1):
    """Drive the sink inside a running loop with one subscriber attached, and
    return every frame that reached that subscriber."""
    import json

    async def _run():
        app = client.app
        app.state.sidecar_loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=64)
        app.state.sidecar_subscribers = {queue: None}
        for _ in range(times):
            client.post("/webhooks/sidecar/events",
                        json={"call_info": {"call_id": call_id},
                              "sidecar_event": event},
                        headers=_auth_header())
        await asyncio.sleep(0)
        frames = []
        while not queue.empty():
            frames.append(json.loads(queue.get_nowait()))
        return frames

    return asyncio.run(_run())


def test_start_event_broadcasts_the_opener(client):
    """ai_sidecar only ticks on speech, so the coach cannot produce the rep's
    opening line. It is synthesized here and lands while the buyer is ringing."""
    from experiences.sidecar import sample_data as sd
    frames = _post_events(client, "sc-open-1", {"type": "start"})
    insights = [f for f in frames if f["type"] == "insight"]
    assert len(insights) == 1
    assert insights[0]["content"] == sd.opener()
    assert insights[0]["call_id"] == "sc-open-1"


def test_opener_fires_only_once_per_call(client):
    """A duplicate start (retry, reconnect) must not re-greet a rep who is
    already three turns in."""
    frames = _post_events(client, "sc-open-2", {"type": "start"}, times=3)
    assert len([f for f in frames if f["type"] == "insight"]) == 1


def test_non_start_events_do_not_greet(client):
    frames = _post_events(client, "sc-open-3", {
        "type": "utterance", "role": "local-caller", "content": "hello"})
    # A buyer utterance now earns an instant coaching line (fast_coach), but
    # never the opener: that stays a `start`-only frame.
    from experiences.sidecar import sample_data as sd
    assert not [f for f in frames if f["type"] == "insight" and f["content"] == sd.opener()]
