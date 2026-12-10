"""Two halves of the same defect: the board counted dead rows as on air, and
there was no way to clear them without hand-running SQL on the deploy host.

The ghost banner was taught to ask SignalWire whether an open row is really up.
The two panels ABOVE it were not, so a console could simultaneously read
"On air: 5", list five calls with running timers, and then say underneath that
none of them are live. The header and the table are the first things read, so
the honest sentence lost.

Closing them was a `sqlite3 showcase.db "UPDATE ..."` in a production shell,
which is not something to do mid-event on the only copy of the database.
"""
from datetime import timedelta

import admin.callcheck as cc
import admin.queries as q
import db as dbmod
from models import Call, utcnow

AUTH = ("admin@sw.com", "adminpw")


def _seed(*calls):
    s = dbmod.SessionLocal()
    try:
        for c in calls:
            s.add(c)
        s.commit()
    finally:
        s.close()


def _stale(call_id, minutes=40, experience="workshop-complete"):
    return Call(call_id=call_id, experience=experience,
                started_at=utcnow() - timedelta(minutes=minutes))


def _statuses(monkeypatch, mapping):
    monkeypatch.setattr(cc, "verify",
                        lambda ids, creds: {c: mapping.get(c, "unknown") for c in ids})


def _row(call_id):
    s = dbmod.SessionLocal()
    try:
        return s.query(Call).filter_by(call_id=call_id).one_or_none()
    finally:
        s.close()


# ------------------------------------- the board stops claiming they are up

def test_a_row_the_platform_does_not_have_is_not_counted_on_air(client, monkeypatch):
    _seed(_stale("dead-1"), _stale("dead-2"))
    _statuses(monkeypatch, {"dead-1": "no-record", "dead-2": "ended"})

    body = client.get("/admin", auth=AUTH).text

    assert "No calls in progress" in body
    # ...and the header stat agrees, rather than reading "On air: 2" above an
    # empty table. Asserted through the JSON the same page polls.
    assert client.get("/admin/api/live", auth=AUTH).json()["stats"]["live_count"] == 0


def test_a_confirmed_live_row_is_still_counted(client, monkeypatch):
    _seed(_stale("up-1"), _stale("dead-1"))
    _statuses(monkeypatch, {"up-1": "live", "dead-1": "no-record"})

    body = client.get("/admin", auth=AUTH).text
    assert "No calls in progress" not in body


def test_an_unverifiable_row_is_left_on_the_board(client, monkeypatch):
    """Not reaching the API is not evidence a call ended. Dropping rows on a
    failed lookup would hide a real stuck call exactly when the platform is
    having a bad day."""
    _seed(_stale("maybe-1"))
    _statuses(monkeypatch, {"maybe-1": "unknown"})

    assert "No calls in progress" not in client.get("/admin", auth=AUTH).text


def test_a_fresh_call_is_never_dropped(client, monkeypatch):
    """Under the ghost threshold nothing is verified, so it must stay listed."""
    _seed(Call(call_id="fresh-1", experience="ginos"))
    monkeypatch.setattr(cc, "verify", lambda ids, creds: {})

    assert "No calls in progress" not in client.get("/admin", auth=AUTH).text


def test_the_polled_board_agrees_with_the_page(client, monkeypatch):
    """/admin/api/live repaints the table on a timer. If it does not filter
    too, the dropped rows reappear seconds after the page loads."""
    _seed(_stale("dead-1"))
    _statuses(monkeypatch, {"dead-1": "no-record"})

    data = client.get("/admin/api/live", auth=AUTH).json()
    assert data["calls"] == []
    assert data["stats"]["live_count"] == 0


# ----------------------------------------------- closing them from the page

def test_closing_stamps_an_end_on_rows_the_platform_does_not_have(client, monkeypatch):
    _seed(_stale("dead-1"), _stale("dead-2"))
    _statuses(monkeypatch, {"dead-1": "no-record", "dead-2": "ended"})

    resp = client.post("/admin/calls/close-stale", auth=AUTH)

    assert resp.status_code == 200
    assert resp.json()["closed"] == 2
    assert _row("dead-1").ended_at is not None
    assert _row("dead-2").ended_at is not None


def test_closing_refuses_to_touch_a_call_that_is_still_up(client, monkeypatch):
    """The whole point of asking the platform. Closing a live call's row would
    hide the one case that actually costs money."""
    _seed(_stale("up-1"))
    _statuses(monkeypatch, {"up-1": "live"})

    resp = client.post("/admin/calls/close-stale", auth=AUTH)

    assert resp.json()["closed"] == 0
    assert _row("up-1").ended_at is None


def test_closing_refuses_when_the_platform_could_not_be_asked(client, monkeypatch):
    _seed(_stale("maybe-1"))
    _statuses(monkeypatch, {"maybe-1": "unknown"})

    assert client.post("/admin/calls/close-stale", auth=AUTH).json()["closed"] == 0
    assert _row("maybe-1").ended_at is None


def test_closing_leaves_fresh_calls_alone(client, monkeypatch):
    _seed(Call(call_id="fresh-1", experience="ginos"))
    monkeypatch.setattr(cc, "verify", lambda ids, creds: {})

    assert client.post("/admin/calls/close-stale", auth=AUTH).json()["closed"] == 0
    assert _row("fresh-1").ended_at is None


def test_a_closed_row_records_no_duration_it_cannot_know(client, monkeypatch):
    """We know it is over; we do not know when it ended. Stamping "now" would
    invent a multi-hour call and skew the median. ended_at == started_at reads
    as the zero-length record it is."""
    _seed(_stale("dead-1"))
    _statuses(monkeypatch, {"dead-1": "no-record"})

    client.post("/admin/calls/close-stale", auth=AUTH)

    row = _row("dead-1")
    assert row.ended_at == row.started_at


def test_closed_rows_do_not_drag_down_the_median(client, monkeypatch):
    """Zero-length records are bookkeeping, not calls that happened."""
    s = dbmod.SessionLocal()
    for i in range(3):
        s.add(Call(call_id=f"real-{i}", experience="ginos",
                   started_at=utcnow() - timedelta(seconds=60),
                   ended_at=utcnow()))
    s.commit()
    s.close()
    before = q.control_room_stats(dbmod.SessionLocal())["median_duration"]

    _seed(_stale("dead-1"), _stale("dead-2"))
    _statuses(monkeypatch, {"dead-1": "no-record", "dead-2": "no-record"})
    client.post("/admin/calls/close-stale", auth=AUTH)

    assert q.control_room_stats(dbmod.SessionLocal())["median_duration"] == before


def test_closing_requires_auth(client):
    assert client.post("/admin/calls/close-stale").status_code == 401


def test_the_control_room_offers_the_button_when_there_is_something_to_close(
        client, monkeypatch):
    _seed(_stale("dead-1"))
    _statuses(monkeypatch, {"dead-1": "no-record"})

    assert "/admin/calls/close-stale" in client.get("/admin", auth=AUTH).text


def test_no_button_when_there_are_no_ghosts(client, monkeypatch):
    _seed(Call(call_id="fresh-1", experience="ginos"))
    monkeypatch.setattr(cc, "verify", lambda ids, creds: {})

    assert "/admin/calls/close-stale" not in client.get("/admin", auth=AUTH).text
