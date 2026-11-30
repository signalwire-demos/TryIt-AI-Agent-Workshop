"""The control room must not claim billing impact it has not checked.

A banner reading "N open with no hangup recorded. These keep billing and hold
a channel." for any row older than ten minutes can be false: such rows are
often 404 at the platform with nothing in-progress on the project.

The page reports what SignalWire says, per row, and says "unverified" when it
could not ask.
"""
from datetime import timedelta

import admin.callcheck as cc
import db as dbmod
from models import Call, utcnow

AUTH = ("admin@sw.com", "adminpw")

OLD = timedelta(minutes=40)


def _ghost(call_id, experience="workshop-complete"):
    return Call(call_id=call_id, experience=experience,
                started_at=utcnow() - OLD)


def _seed(*calls):
    s = dbmod.SessionLocal()
    try:
        for c in calls:
            s.add(c)
        s.commit()
    finally:
        s.close()


def _with_statuses(monkeypatch, mapping):
    monkeypatch.setattr(cc, "verify", lambda ids, creds: {
        cid: mapping.get(cid, "unknown") for cid in ids})


def test_stale_rows_are_not_described_as_billing(client, monkeypatch):
    """Every open row is unknown to the platform."""
    _seed(_ghost("g1"), _ghost("g2"))
    _with_statuses(monkeypatch, {"g1": "no-record", "g2": "no-record"})

    body = client.get("/admin", auth=AUTH).text

    assert "keep billing and hold a channel" not in body
    assert "None are live" in body


def test_a_genuinely_live_call_is_still_called_out(client, monkeypatch):
    """The alarm has to keep working, or muting it was the wrong fix."""
    _seed(_ghost("g1"), _ghost("g2"))
    _with_statuses(monkeypatch, {"g1": "in-progress", "g2": "no-record"})
    monkeypatch.setattr(cc, "verify", lambda ids, creds: {
        "g1": "live", "g2": "no-record"})

    body = client.get("/admin", auth=AUTH).text

    assert "1 still live" in body
    assert "still billing" in body


def test_each_ghost_row_carries_what_the_platform_said(client, monkeypatch):
    _seed(_ghost("g1"), _ghost("g2"), _ghost("g3"))
    _with_statuses(monkeypatch, {"g1": "live", "g2": "ended", "g3": "no-record"})

    body = client.get("/admin", auth=AUTH).text

    assert "live on platform" in body
    assert "ended on platform" in body
    assert "no platform record" in body


def test_an_unreachable_platform_degrades_to_unverified(client, monkeypatch):
    _seed(_ghost("g1"))
    _with_statuses(monkeypatch, {"g1": "unknown"})

    body = client.get("/admin", auth=AUTH).text

    assert client.get("/admin", auth=AUTH).status_code == 200
    assert "unverified" in body
    assert "keep billing and hold a channel" not in body


def test_the_page_survives_the_checker_raising(client, monkeypatch):
    """callcheck.verify promises not to raise; the page must not depend on
    that promise being kept."""
    _seed(_ghost("g1"))

    def boom(ids, creds):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(cc, "verify", boom)

    resp = client.get("/admin", auth=AUTH)
    assert resp.status_code == 200
    assert "unverified" in resp.text


def test_no_ghosts_means_no_banner_and_no_lookups(client, monkeypatch):
    """A fresh row is not a ghost, and must not cost an API call."""
    _seed(Call(call_id="fresh", experience="ginos"))

    def boom(ids, creds):
        raise AssertionError("must not verify a call that is not a ghost")
    monkeypatch.setattr(cc, "verify", boom)

    body = client.get("/admin", auth=AUTH).text
    assert "no hangup recorded" not in body
