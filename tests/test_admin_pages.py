"""The six admin console pages.

All of them sit behind the same basic auth the single admin page used, and
each one has to render on an empty database -- a fresh deploy opens the
console before any call has ever happened.
"""
import pytest

import db as dbmod
from models import Call, ConnectedSpace, EngagementEvent, utcnow

AUTH = ("admin@sw.com", "adminpw")

PAGES = ["/admin", "/admin/calls", "/admin/funnel", "/admin/fleet",
         "/admin/tape", "/admin/validator"]


@pytest.mark.parametrize("path", PAGES)
def test_every_page_requires_auth(client, path):
    assert client.get(path).status_code == 401


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders_on_an_empty_database(client, path):
    r = client.get(path, auth=AUTH)
    assert r.status_code == 200, path
    assert "Admin" in r.text or "admin" in r.text


@pytest.mark.parametrize("path", PAGES)
def test_every_page_503s_when_admin_is_unconfigured(client, path):
    client.app.state.settings.admin_password = ""
    assert client.get(path, auth=AUTH).status_code == 503


@pytest.mark.parametrize("path", PAGES)
def test_every_page_carries_the_console_nav(client, path):
    """Six pages is a console, not six URLs. Each must link to the others."""
    r = client.get(path, auth=AUTH)
    for other in PAGES:
        assert f'href="{other}"' in r.text, f"{path} does not link to {other}"


# ------------------------------------------------------------- control room

def test_control_room_shows_live_calls_and_flags_ghosts(client):
    from datetime import timedelta
    s = dbmod.SessionLocal()
    s.add(Call(call_id="cr-live", experience="guacamole"))
    s.add(Call(call_id="cr-ghost", experience="ginos",
               started_at=utcnow() - timedelta(minutes=30)))
    s.commit()
    s.close()

    r = client.get("/admin", auth=AUTH)
    assert r.status_code == 200
    assert "guacamole" in r.text
    assert "ginos" in r.text
    assert "Ghost" in r.text or "ghost" in r.text


def test_control_room_live_json_endpoint(client):
    s = dbmod.SessionLocal()
    s.add(Call(call_id="json-1", experience="bobbys"))
    s.commit()
    s.close()

    r = client.get("/admin/api/live", auth=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["stats"]["live_count"] == 1
    assert body["calls"][0]["experience"] == "bobbys"


def test_live_json_requires_auth(client):
    assert client.get("/admin/api/live").status_code == 401


# ------------------------------------------------------------- call inspector

def test_calls_page_lists_and_searches(client):
    s = dbmod.SessionLocal()
    s.add(Call(call_id="ci-1", experience="ginos", summary="Large pepperoni"))
    s.add(Call(call_id="ci-2", experience="bobbys", summary="Table for four"))
    s.commit()
    s.close()

    r = client.get("/admin/calls", auth=AUTH)
    assert "pepperoni" in r.text and "Table for four" in r.text

    r = client.get("/admin/calls?q=pepperoni", auth=AUTH)
    assert "pepperoni" in r.text
    assert "Table for four" not in r.text


def test_calls_page_renders_post_prompt_data_as_fields(client):
    s = dbmod.SessionLocal()
    s.add(Call(call_id="ci-3", experience="guacamole", summary="Ordered tacos",
               post_prompt_data={"order_number": 417, "total": 15.66}))
    s.commit()
    s.close()

    r = client.get("/admin/calls?call_id=ci-3", auth=AUTH)
    assert r.status_code == 200
    assert "order_number" in r.text and "417" in r.text
    assert "Ordered tacos" in r.text


def test_calls_page_survives_an_unknown_call_id(client):
    r = client.get("/admin/calls?call_id=does-not-exist", auth=AUTH)
    assert r.status_code == 200


# --------------------------------------------------------------------- funnel

def test_funnel_page_shows_stages_and_connected_spaces(client):
    s = dbmod.SessionLocal()
    s.add(Call(call_id="fn-1", experience="ginos", session_id="fs-1"))
    s.add(ConnectedSpace(session_id="fs-1", project_id="proj-aaaaaaaa",
                         space_name="acme.signalwire.com"))
    s.add(ConnectedSpace(session_id="fs-2", project_id="proj-bbbbbbbb",
                         space_name="beta.signalwire.com",
                         workshop_done_at=utcnow()))
    s.add(EngagementEvent(session_id="fs-1", event_type="demo_claimed",
                          experience="ginos"))
    s.commit()
    s.close()

    r = client.get("/admin/funnel", auth=AUTH)
    assert "Tried a demo" in r.text
    assert "acme.signalwire.com" in r.text
    assert "beta.signalwire.com" in r.text
    # Carried over from the original admin page: never render a full project id.
    assert "proj-aaaaaaaa" not in r.text
    assert "ginos" in r.text


# ---------------------------------------------------------------------- fleet

def test_fleet_page_lists_experiences_with_counts(client):
    s = dbmod.SessionLocal()
    s.add(Call(call_id="fl-1", experience="guacamole"))
    s.commit()
    s.close()

    r = client.get("/admin/fleet", auth=AUTH)
    assert "guacamole" in r.text
    assert "cinebot" in r.text


# ----------------------------------------------------------------------- tape

def test_tape_page_interleaves_and_filters(client):
    s = dbmod.SessionLocal()
    s.add(Call(call_id="tp-1", experience="ginos"))
    s.add(ConnectedSpace(session_id="ts-1", project_id="p", space_name="t.sw.com"))
    s.commit()
    s.close()

    r = client.get("/admin/tape", auth=AUTH)
    assert "Call started" in r.text
    assert "Space connected" in r.text

    r = client.get("/admin/tape?kind=call", auth=AUTH)
    assert "Call started" in r.text
    assert "Space connected" not in r.text


# ------------------------------------------------------------------ validator

def test_validator_page_renders_without_a_run(client):
    """Opening the page must not fire 15 subprocesses. It shows the last
    result and a button; running is explicit."""
    import admin.validator as validator
    validator._last_report = None

    r = client.get("/admin/validator", auth=AUTH)
    assert r.status_code == 200
    assert "Run validation" in r.text


def test_validator_page_shows_a_cached_report(client, monkeypatch):
    import admin.validator as validator
    monkeypatch.setattr(validator, "_last_report", {
        "generated_at": "2026-08-04T15:00:00+00:00", "duration_ms": 1200,
        "total": 2, "passed": 1, "failed": 1, "ok": False,
        "results": [
            {"key": "ginos", "title": "Ginos Pizza", "ok": False, "swml_ok": True,
             "tools": [], "tool_count": 29, "expected_count": 30,
             "missing_tools": [], "duration_ms": 600, "group": "", "channel": "voice",
             "path": "experiences/ginos/agent.py",
             "error": "Registry declares 30 tools, agent registered 29"},
            {"key": "santa", "title": "Santa", "ok": True, "swml_ok": True,
             "tools": [], "tool_count": 3, "expected_count": 3,
             "missing_tools": [], "duration_ms": 600, "group": "", "channel": "video",
             "path": "experiences/santa/agent.py", "error": None},
        ],
    })

    r = client.get("/admin/validator", auth=AUTH)
    assert "Ginos Pizza" in r.text
    assert "Registry declares 30 tools" in r.text
    assert "1/2 healthy" in r.text


def test_validator_run_endpoint_invokes_the_runner(client, monkeypatch):
    import admin.validator as validator
    called = {}

    def fake_run_all():
        called["yes"] = True
        return {"generated_at": "x", "duration_ms": 1, "total": 0, "passed": 0,
                "failed": 0, "ok": False, "results": []}

    monkeypatch.setattr(validator, "run_all", fake_run_all)
    r = client.post("/admin/validator/run", auth=AUTH)
    assert r.status_code == 200
    assert called.get("yes")
    assert r.json()["total"] == 0


def test_validator_run_requires_auth(client):
    assert client.post("/admin/validator/run").status_code == 401
