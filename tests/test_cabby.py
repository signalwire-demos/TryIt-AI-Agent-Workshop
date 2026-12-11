"""Cabby port: registry contract, hosted UI, token minting, dashboard API,
click-to-call wiring, and the swml_user_event instrumentation contract."""
from pathlib import Path

from experiences.registry import get


def test_registry_entry():
    e = get("cabby")
    assert e["route"] == "/agents/cabby"
    assert e["group"] == "Booking & intake"
    assert e["channel"] == "voice" and e["live"] is True
    assert e["hosted_ui"] is True
    assert e["agent_factory"] is not None
    assert e["external_url"] is None


def test_agent_tools_present(tmp_path, monkeypatch):
    monkeypatch.setenv("CABBY_DB_PATH", f"{tmp_path}/cabby.db")
    agent = get("cabby")["agent_factory"]()
    fns = agent._tool_registry.get_all_functions()
    assert {
        "register_customer", "validate_address", "calculate_fare",
        "confirm_booking", "cancel_booking", "save_address",
        "summarize_conversation",
    } <= set(fns.keys())


def test_apps_static_mount_serves_cabby_ui(client):
    r = client.get("/apps/cabby/")
    assert r.status_code == 200
    assert "Cabby" in r.text


def test_appjs_wired_to_token_endpoint():
    js = (Path(__file__).resolve().parent.parent
          / "web" / "apps" / "cabby" / "app.js").read_text()
    assert "/api/token/cabby" in js
    assert "/get_token" not in js


def test_bridge_and_sdk_script_included():
    html = (Path(__file__).resolve().parent.parent
            / "web" / "apps" / "cabby" / "index.html").read_text()
    sdk = "cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js"
    assert "/apps/_bridge.js" in html and sdk in html
    # The bridge subclasses the SDK's client, so it loads after it.
    assert html.index(sdk) < html.index("/apps/_bridge.js")
    assert "@signalwire/client" not in html


def test_appjs_uses_the_v4_api():
    js = (Path(__file__).resolve().parent.parent
          / "web" / "apps" / "cabby" / "app.js").read_text()
    assert "new SW.SignalWire(new SW.StaticCredentialProvider(" in js
    assert "callClient.dial(tokenData.address, {" in js
    for gone in ("rootElement", "room.joined", "room.left", ".start()", "SignalWire.SignalWire({"):
        assert gone not in js, gone


def test_call_card_present_next_to_vanity_number():
    html = (Path(__file__).resolve().parent.parent
            / "web" / "apps" / "cabby" / "index.html").read_text()
    assert "1-385-GOCABBY" in html
    assert 'id="call-btn"' in html
    assert 'id="hangup-btn"' in html


def _connect(client, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})


def test_token_mints_for_cabby(client, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    monkeypatch.setattr(provision, "ensure_handler",
                         lambda creds, key, settings: {
                             "resource_id": "h", "address_id": "a-1", "address": "/cabby"})
    monkeypatch.setattr(provision, "mint_guest_token", lambda creds, addr_id: "tok")
    r = client.get("/api/token/cabby")
    assert r.status_code == 200
    data = r.json()
    assert data["token"] == "tok" and data["address"] == "/cabby"


def test_bookings_dashboard_endpoint_empty(client):
    r = client.get("/api/experiences/cabby/api/bookings")
    assert r.status_code == 200
    data = r.json()
    assert data == {"bookings": []}


def test_bookings_dashboard_endpoint_reflects_a_booking(tmp_path, monkeypatch):
    monkeypatch.setenv("CABBY_DB_PATH", f"{tmp_path}/cabby_booked.db")
    from experiences.cabby import database as cabby_db
    db = cabby_db.ensure_db()
    customer = db.create_customer("+15551234567", "Ada Lovelace")
    db.create_trip(
        customer_id=customer["id"],
        pickup_address="100 Main St", pickup_lat=1.0, pickup_lng=2.0,
        destination_address="200 Elm St", destination_lat=3.0, destination_lng=4.0,
        distance_meters=5000, duration_seconds=600, fare_estimate=18.5,
    )
    rows = cabby_db.Database().get_all_bookings()
    assert len(rows) == 1
    assert rows[0]["customer_name"] == "Ada Lovelace"
    assert rows[0]["fare_estimate"] == 18.5


def test_bookings_endpoint_masks_customer_pii(client):
    """The public dashboard endpoint must never leak a raw caller phone
    number or full name — same redaction pattern bobbys/afterhours use
    (_mask_phone/_short_name), not the raw DB row."""
    from experiences.cabby import database as cabby_db
    db = cabby_db.ensure_db()
    customer = db.create_customer("+15551234567", "Ada Lovelace")
    db.create_trip(
        customer_id=customer["id"],
        pickup_address="100 Main St", pickup_lat=1.0, pickup_lng=2.0,
        destination_address="200 Elm St", destination_lat=3.0, destination_lng=4.0,
        distance_meters=5000, duration_seconds=600, fare_estimate=18.5,
    )
    r = client.get("/api/experiences/cabby/api/bookings")
    assert r.status_code == 200
    bookings = r.json()["bookings"]
    assert len(bookings) == 1
    booking = bookings[0]
    assert "+15551234567" not in booking["customer_phone"]
    assert "1234567" not in booking["customer_phone"]
    assert booking["customer_phone"] == "***-4567"
    assert booking["customer_name"] == "Ada L."


def test_phone_endpoint_no_pstn_number(client):
    r = client.get("/api/experiences/cabby/api/phone")
    assert r.status_code == 200
    data = r.json()
    assert data["phone_number"] is None
    assert data["display"] == "1-385-GOCABBY"


def test_no_add_action_user_event(tmp_path, monkeypatch):
    """The invalid add_action("user_event", ...) pattern (the guacamole bug)
    must never appear in the ported agent -- every UI/log event goes through
    swml_user_event (here, via ShowcaseAgentMixin's automatic tool_activity
    instrumentation)."""
    src = (Path(__file__).resolve().parent.parent
           / "experiences" / "cabby" / "agent.py").read_text()
    assert src.count('add_action("user_event"') == 0


def test_tool_handler_emits_swml_user_event(tmp_path, monkeypatch):
    """A tool call must produce a tool_activity swml_user_event via the
    showcase instrumentation wrapper (experiences/common.py), not a raw
    add_action call."""
    monkeypatch.setenv("CABBY_DB_PATH", f"{tmp_path}/cabby_evt.db")
    agent = get("cabby")["agent_factory"]()
    fns = agent._tool_registry.get_all_functions()
    register_customer = fns["register_customer"].handler
    result = register_customer(
        {"name": "Grace Hopper"},
        {"global_data": {"caller_phone": "+15559876543"}},
    )
    actions = result.to_dict().get("action", [])

    def _user_events(action_list):
        for a in action_list:
            swml = a.get("SWML")
            if not swml:
                continue
            for item in swml.get("sections", {}).get("main", []):
                ue = item.get("user_event")
                if ue:
                    yield ue.get("event", {})

    events = list(_user_events(actions))
    assert any(e.get("type") == "tool_activity" for e in events)


# --- a missing geocoding key must not read as a bad address ----------------
#
# With GOOGLE_MAPS_API_KEY unset, validate_address returns None before making
# any request, so a real address would be answered with "I couldn't find that
# address." That blames the caller for a key the operator never set, and the
# only escape is to keep guessing addresses. These tests pin the honest reply.

def _cabby(tmp_path, monkeypatch, key=None):
    monkeypatch.setenv("CABBY_DB_PATH", f"{tmp_path}/cabby.db")
    if key is None:
        monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    else:
        monkeypatch.setenv("GOOGLE_MAPS_API_KEY", key)
    from experiences.registry import get
    return get("cabby")["agent_factory"]()


def _validate(agent, address="1400 South Lake Shore Drive, Chicago, Illinois"):
    fn = agent._tool_registry.get_all_functions()["validate_address"]
    handler = getattr(fn, "handler", None) or fn
    return handler({"address": address, "address_type": "pickup"},
                   {"global_data": {}})


def test_no_geocoding_key_does_not_blame_the_callers_address(tmp_path, monkeypatch):
    """With no key, nothing was looked up, so "I couldn't find that address"
    is a false statement about the caller's input."""
    agent = _cabby(tmp_path, monkeypatch, key=None)
    said = str(_validate(agent).response).lower()
    assert "couldn't find that address" not in said, (
        "with no API key nothing was looked up; this message tells the caller "
        "their real address is wrong and invites them to guess again")
    # It must say the lookup itself is unavailable.
    assert any(w in said for w in ("unavailable", "isn't available",
                                   "is not available", "can't look up",
                                   "cannot look up")), said


def test_missing_geocoding_key_warns_once_at_boot(tmp_path, monkeypatch, caplog):
    """The operator is the only person who can fix this, and nothing in any
    deploy log said the key was missing. Same guard cinebot got for TMDB."""
    import logging
    with caplog.at_level(logging.WARNING):
        _cabby(tmp_path, monkeypatch, key=None)
    assert "GOOGLE_MAPS_API_KEY" in caplog.text
    assert "cabby" in caplog.text.lower()


def test_a_configured_key_still_reports_a_genuinely_unknown_address(tmp_path, monkeypatch):
    """The honest not-found path has to survive: with a key present and the
    lookup returning nothing, the address really was not found."""
    agent = _cabby(tmp_path, monkeypatch, key="test-key")
    monkeypatch.setattr(agent.maps, "validate_address",
                        lambda *a, **k: None)
    said = str(_validate(agent, "asdfqwer zzz").response).lower()
    assert "couldn't find that address" in said


def test_no_boot_warning_when_the_key_is_configured(tmp_path, monkeypatch, caplog):
    import logging
    with caplog.at_level(logging.WARNING):
        _cabby(tmp_path, monkeypatch, key="test-key")
    assert "GOOGLE_MAPS_API_KEY" not in caplog.text


def test_validate_address_does_not_depend_on_an_sdk_attribute(tmp_path, monkeypatch):
    """The no-key check read self.maps.api_key, reaching into the SDK client.
    If that attribute is ever renamed the read raises AttributeError INSIDE a
    live SWAIG call -- turning a graceful degradation into a 500 mid-call,
    which is worse than the bug being fixed. Keep our own copy."""
    agent = _cabby(tmp_path, monkeypatch, key=None)
    del agent.maps.api_key                       # simulate an SDK rename
    said = str(_validate(agent).response).lower()
    assert "unavailable" in said or "isn't available" in said


def test_fare_does_not_blame_the_addresses_when_routing_is_unavailable(tmp_path, monkeypatch):
    """calculate_fare said "I couldn't calculate the route. Please verify the
    addresses." That is the same false accusation as the address bug, and it
    IS reachable with a key present: the Routes API is enabled separately from
    Places, so geocoding can succeed and routing still be refused."""
    agent = _cabby(tmp_path, monkeypatch, key="test-key")
    monkeypatch.setattr(agent.maps, "compute_route", lambda *a, **k: None)
    fn = agent._tool_registry.get_all_functions()["calculate_fare"]
    handler = getattr(fn, "handler", None) or fn
    said = str(handler({}, {"global_data": {"booking_state": {
        "pickup": {"lat": 41.5, "lng": -87.9, "address": "A"},
        "destination": {"lat": 41.6, "lng": -87.8, "address": "B"},
    }}}).response).lower()
    assert "verify the addresses" not in said, (
        "blames the caller's addresses for a routing failure they did not cause")


def test_cabby_geocodes_through_places_api_new(tmp_path, monkeypatch):
    """The agent must use the NEW Places client. With only "Places API (New)"
    enabled on the project -- which is what Google's console steers you to --
    every legacy call is refused, which is what broke the live demo."""
    from experiences.cabby.places import PlacesClient
    agent = _cabby(tmp_path, monkeypatch, key="test-key")
    assert isinstance(agent.places, PlacesClient)
    assert agent.places.api_key == "test-key"


def test_validate_address_routes_through_the_new_client(tmp_path, monkeypatch):
    agent = _cabby(tmp_path, monkeypatch, key="test-key")
    seen = {}

    def fake(input_text, bias_lat=None, bias_lng=None):
        seen["input"] = input_text
        return {"address": "1060 W Addison St, Chicago, IL 60613, USA",
                "lat": 41.9484, "lng": -87.6553}
    monkeypatch.setattr(agent.places, "validate_address", fake)
    # The legacy client must not be consulted for addresses any more.
    monkeypatch.setattr(agent.maps, "validate_address",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("legacy Places client was used")))

    said = str(_validate(agent).response)
    assert seen["input"] == "1400 South Lake Shore Drive, Chicago, Illinois"
    assert "1060 W Addison St" in said


def test_fares_still_use_the_routes_api_client(tmp_path, monkeypatch):
    """routes.googleapis.com is already the current product, so compute_route
    stays on the SDK client. Only Places moved."""
    agent = _cabby(tmp_path, monkeypatch, key="test-key")
    assert hasattr(agent.maps, "compute_route")
