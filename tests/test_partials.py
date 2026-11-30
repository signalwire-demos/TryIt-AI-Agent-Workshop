def test_partial_returns_fragment(client):
    # assistant_live stands in for the concierge, which is hidden now and whose
    # /partial route 404s with it.
    r = client.get("/experiences/assistant_live/partial")
    assert r.status_code == 200
    body = r.text
    assert 'data-demo="assistant_live"' in body
    assert "<html" not in body.lower()
    assert "video-container" in body  # stage still present


def test_partial_unknown_404(client):
    assert client.get("/experiences/nope/partial").status_code == 404


def test_all_demo_partials_ok(client):
    from experiences.registry import EXPERIENCES
    for e in EXPERIENCES:
        if not e["live"] or e.get("hidden"):
            continue
        assert client.get(f"/experiences/{e['key']}/partial").status_code == 200


def test_blackjack_preview_matches_call_avatar(client):
    """Blackjack now redirects to its real signalwire-demos UI, which mounts
    the live dealer video straight into #video-container once the call
    connects -- there is no separate synthetic preview that could drift
    from the live call's avatar, and no generic placeholder photo."""
    body = client.get("/experiences/blackjack/partial").text
    assert 'id="video-container"' in body
    assert "/static/sigmond.png" not in body


def test_ginos_redirects_to_real_ui(client):
    """Gino's Pizza now redirects to its real signalwire-demos UI (Task 5),
    which builds the pizza on its own canvas -- there is no generic
    orb-stage placeholder to check for anymore."""
    body = client.get("/experiences/ginos/partial").text
    assert "Gino's Pizza" in body
    assert "pizza-canvas-wrapper" in body


def test_utility_redirects_to_real_ui(client):
    """Volt Electric now redirects to its real signalwire-demos UI (Task 8),
    a dashboard-only app hosted verbatim in an iframe -- there is no orb
    stage or generic placeholder photo to check for anymore."""
    r = client.get("/experiences/utility/partial")
    assert r.status_code == 200
    assert str(r.url).endswith("/apps/utility/")
    assert "Volt Electric" in r.text
    assert "/static/sigmond.png" not in r.text


def test_sidecar_has_coach_surface(client):
    body = client.get("/experiences/sidecar/partial").text
    assert 'id="orb-stage"' in body
    assert 'id="coach-hero"' in body
    assert 'id="coach-log"' in body
    assert 'id="sidecar-transcript"' in body
    assert 'id="sidecar-context"' in body


def test_concierge_placeholder_matches_agent_idle_video(client):
    """The pre-call placeholder must play the same idle clip the live agent
    streams (video_idle_file = 2026_sigmond_idle_1080.mp4), not another demo's.

    Read from the template rather than over HTTP: the concierge is hidden, so
    its /partial route 404s, but the markup parity this pins is between the
    template and web/concierge.js and both still ship. Keeping it as a file
    read means the guarantee survives the hide instead of being deleted with
    it -- and still holds the day the concierge comes back.
    """
    import pathlib
    partial = (pathlib.Path(__file__).resolve().parent.parent
               / "templates" / "partials" / "concierge_content.html").read_text()
    assert "2026_sigmond_idle_1080.mp4" in partial
    assert "guacamole/sigmond_cc_idle.mp4" not in partial

    # web/concierge.js builds the same placeholder via JS (placeholderHtml)
    # after a call ends -- pin that copy too, or a revert there alone would
    # slip past the assertions above while still going green.
    js = client.get("/static/concierge.js").text
    assert "2026_sigmond_idle_1080.mp4" in js
    assert "guacamole/sigmond_cc_idle.mp4" not in js


def test_native_partials_put_console_in_side_rail(client):
    # Every native demo partial that ships a governance console (Task 8)
    # must put it in the sticky .demo-side rail, not full-width below the
    # fold -- "system-directed AI" is the headline, not an afterthought.
    # concierge dropped from the loop: hidden, so its /partial route 404s.
    for key in ("sidecar", "veronica", "assistant", "assistant_live"):
        r = client.get(f"/experiences/{key}/partial")
        body = r.text
        assert 'class="demo-grid"' in body
        assert 'demo-side' in body and 'tool-console' in body
