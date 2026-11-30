import db as dbmod


def make_agent(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/b.db")
    from experiences.bobbys.agent import BobbysAgent
    return BobbysAgent()


def test_identity_and_cap(tmp_path):
    agent = make_agent(tmp_path)
    assert agent.get_name() == "bobbys" and agent.route == "/agents/bobbys"
    assert "max_duration" in agent._render_swml()


def test_thirteen_tools_render(tmp_path):
    swml = make_agent(tmp_path)._render_swml()
    for tool in ("start_new_reservation", "set_reservation_name", "set_party_size",
                 "set_reservation_date", "set_reservation_time", "set_phone_number",
                 "set_special_requests", "check_availability", "confirm_reservation",
                 "lookup_reservation", "modify_reservation",
                 "cancel_existing_reservation", "cancel_flow"):
        assert tool in swml


def test_store_is_instance_scoped(tmp_path):
    a1 = make_agent(tmp_path)
    from experiences.bobbys.agent import BobbysAgent
    a2 = BobbysAgent()
    a1.reservations["r1"] = {"id": "r1"}
    assert "r1" not in a2.reservations


def test_slot_booking_roundtrip(tmp_path):
    agent = make_agent(tmp_path)
    date, time = "2026-08-01", "19:00"
    for _ in range(5):
        assert agent.book_slot(date, time, "r1") is True
    assert agent.book_slot(date, time, "r6") is False  # MAX_PER_SLOT = 5
    agent.release_slot(date, time, "r1")
    assert agent.book_slot(date, time, "r6") is True


def test_reservations_endpoint(client):
    body = client.get("/api/experiences/bobbys/reservations").json()
    assert body == {"reservations": {}, "total_count": 0}


def test_reservations_endpoint_redacts_pii(client):
    agent = client.app.state.agents["bobbys"]
    agent.reservations["r1"] = {
        "id": "r1",
        "date": "2026-08-01",
        "time": "19:00",
        "party_size": 2,
        "status": "confirmed",
        "name": "Jane Diner",
        "phone": "+15551234567",
        "special_requests": "peanut allergy",
    }
    body = client.get("/api/experiences/bobbys/reservations").json()
    assert body["total_count"] == 1
    reservation = body["reservations"]["2026-08-01"][0]
    assert reservation["name"] == "Jane D."
    assert "Diner" not in reservation["name"]
    assert reservation["phone"] == "***-4567"
    assert "special_requests" not in reservation
    # The agent's own store must never be mutated by the redaction.
    assert agent.reservations["r1"]["phone"] == "+15551234567"
    assert agent.reservations["r1"]["special_requests"] == "peanut allergy"


def test_video_urls_reuse_phase1_sigmond_files(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_URL", "https://show.example.com")
    agent = make_agent(tmp_path)
    agent.on_swml_request({"call": {"call_id": "b-1"}}, "/agents/bobbys")
    swml = agent._render_swml()
    assert "https://mcdn.signalwire.com/videos/2026_sigmond_idle_1080.mp4" in swml
    assert "https://mcdn.signalwire.com/videos/2026_sigmond_talking_1080.mp4" in swml
