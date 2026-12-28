"""Volt Electric port: mock-only, PIN-gated account flows, masked UI events."""
import os
from experiences.registry import get


def test_registry_entry():
    e = get("utility")
    assert e["route"] == "/agents/utility"
    assert e["group"] == "Real-world integrations"
    assert e["channel"] == "voice" and e["live"] is True


def test_agent_builds_and_seeds(tmp_path, monkeypatch):
    monkeypatch.setenv("UTILITY_DB_PATH", str(tmp_path / "volt.db"))
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", str(tmp_path / "state.db"))
    agent = get("utility")["agent_factory"]()
    assert agent.get_name() == "utility"
    assert (tmp_path / "volt.db").exists()


def test_inbound_tools_present(tmp_path, monkeypatch):
    monkeypatch.setenv("UTILITY_DB_PATH", str(tmp_path / "volt.db"))
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", str(tmp_path / "state.db"))
    agent = get("utility")["agent_factory"]()
    names = set(agent._tool_registry.get_all_functions().keys())
    assert {"route_intent", "lookup_customer", "validate_pin", "get_balance",
            "process_payment", "report_outage", "check_outage_status",
            "request_start_service", "request_stop_service",
            "request_move_service", "get_usage_history",
            "get_service_request_status", "log_call", "restart"} <= names


def test_no_outbound_or_scheduler_ported():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent
           / "experiences" / "utility" / "agent.py").read_text()
    for banned in ("apscheduler", "mangum", "outbound_runner", "OutboundAgent"):
        assert banned.lower() not in src.lower()


def test_partial_renders(client):
    # Volt Electric is now the real signalwire-demos UI (Task 8), hosted
    # verbatim in an iframe: /experiences/utility/partial redirects to
    # /apps/utility/ instead of rendering the old showcase partial.
    r = client.get("/experiences/utility/partial")
    assert r.status_code == 200
    assert str(r.url).endswith("/apps/utility/")
    assert "Volt Electric" in r.text


def test_hosted_ui_uses_the_v4_sdk():
    from pathlib import Path
    app = Path(__file__).resolve().parent.parent / "web" / "apps" / "utility"
    html = (app / "index.html").read_text()
    sdk = "cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js"
    assert sdk in html and "@signalwire/client" not in html
    assert html.index(sdk) < html.index("/apps/_bridge.js")
    js = (app / "app.js").read_text()
    assert "/api/token/utility" in js
    assert "new SW.SignalWire(new SW.StaticCredentialProvider(" in js
    assert "callClient.dial(tokenData.address, {" in js
    for gone in ("rootElement", "room.joined", "room.left", ".start()", "SignalWire.SignalWire({"):
        assert gone not in js, gone
