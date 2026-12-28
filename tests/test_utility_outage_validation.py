"""The outage write routes are anonymous (the shared dashboard uses them), so
what they store must be safe to render for every other visitor."""
from fastapi.testclient import TestClient

import app as appmod

BASE = "/api/experiences/utility/api/outages"
SCRIPT = '<img src=x onerror="alert(1)">'


def _client():
    return TestClient(appmod.create_server().app)


def test_dashboard_style_create_still_works():
    # The dashboard sends free-text restoration estimates like this one.
    r = _client().post(BASE, json={"zone": "Zone A", "description": "Line down",
                                   "estimated_restoration": "2 hours"})
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_non_numeric_affected_customers_is_refused():
    r = _client().post(BASE, json={"zone": "Zone A", "description": "x",
                                   "affected_customers": SCRIPT})
    assert r.status_code == 400


def test_overlong_or_non_text_fields_are_refused():
    c = _client()
    assert c.post(BASE, json={"zone": "Z" * 201, "description": "x"}).status_code == 400
    assert c.post(BASE, json={"zone": ["Zone A"], "description": "x"}).status_code == 400
    assert c.post(BASE, json={"zone": "Zone A", "description": "x",
                              "estimated_restoration": "y" * 101}).status_code == 400


def test_status_must_be_a_known_value():
    c = _client()
    oid = c.post(BASE, json={"zone": "Zone B", "description": "x"}).json()["outage_id"]
    assert c.put(f"{BASE}/{oid}", json={"status": SCRIPT}).status_code == 400
    assert c.put(f"{BASE}/{oid}", json={"status": "resolved"}).status_code == 200


def test_resolved_at_must_be_a_time():
    c = _client()
    oid = c.post(BASE, json={"zone": "Zone C", "description": "x"}).json()["outage_id"]
    assert c.put(f"{BASE}/{oid}", json={"resolved_at": SCRIPT}).status_code == 400


def test_dashboard_escapes_every_outage_field():
    """Server validation is one layer; the page must not trust stored rows."""
    from pathlib import Path
    js = (Path(__file__).resolve().parent.parent / "web/apps/utility/app.js").read_text()
    for raw in ("${o.status}", "${o.affected_customers}", "return ts;"):
        assert raw not in js, f"unescaped outage field in app.js: {raw}"
