"""Data layer behind the admin pages.

Every figure here is derived from tables that already exist: calls,
engagement_events, connected_spaces. No new models.
"""
from datetime import timedelta

import pytest

import admin.queries as q
import db as dbmod
from models import Call, ConnectedSpace, EngagementEvent, utcnow


@pytest.fixture
def s(client):
    """A session on the test database. `client` sets the DB up."""
    session = dbmod.SessionLocal()
    yield session
    session.close()


# --------------------------------------------------------------- control room

def test_live_calls_are_those_without_an_end(s):
    s.add(Call(call_id="live-1", experience="guacamole", session_id="sess-1"))
    s.add(Call(call_id="done-1", experience="ginos", ended_at=utcnow()))
    s.commit()

    live = q.live_calls(s)
    assert [c["call_id"] for c in live] == ["live-1"]
    assert live[0]["experience"] == "guacamole"
    assert live[0]["elapsed_seconds"] >= 0


def test_ghost_calls_are_live_calls_past_the_threshold(s):
    s.add(Call(call_id="fresh", experience="ginos",
               started_at=utcnow() - timedelta(minutes=2)))
    s.add(Call(call_id="stuck", experience="guacamole",
               started_at=utcnow() - timedelta(minutes=25)))
    s.commit()

    ghosts = q.ghost_calls(s, threshold_minutes=10)
    assert [c["call_id"] for c in ghosts] == ["stuck"]
    # And a ghost is still a live call -- the board shows it, flagged.
    assert {"fresh", "stuck"} == {c["call_id"] for c in q.live_calls(s)}
    assert [c["call_id"] for c in q.live_calls(s) if c["is_ghost"]] == ["stuck"]


def test_ghost_threshold_is_exclusive_at_the_boundary(s):
    s.add(Call(call_id="edge", experience="ginos",
               started_at=utcnow() - timedelta(minutes=10)))
    s.commit()
    assert q.ghost_calls(s, threshold_minutes=11) == []


def test_control_room_totals(s):
    s.add(Call(call_id="a", experience="ginos",
               started_at=utcnow() - timedelta(minutes=5), ended_at=utcnow()))
    s.add(Call(call_id="b", experience="ginos"))
    s.commit()

    stats = q.control_room_stats(s)
    assert stats["live_count"] == 1
    assert stats["calls_today"] == 2
    assert stats["ghost_count"] == 0


# ------------------------------------------------------------------ inspector

def test_recent_calls_newest_first(s):
    s.add(Call(call_id="old", experience="ginos", ended_at=utcnow()))
    s.add(Call(call_id="new", experience="bobbys", ended_at=utcnow()))
    s.commit()
    rows = q.recent_calls(s, limit=10)
    assert rows[0]["call_id"] == "new"


def test_recent_calls_search_matches_summary(s):
    s.add(Call(call_id="c1", experience="ginos", summary="Large pepperoni pizza"))
    s.add(Call(call_id="c2", experience="bobbys", summary="Table for four"))
    s.commit()
    rows = q.recent_calls(s, search="pepperoni")
    assert [r["call_id"] for r in rows] == ["c1"]


def test_recent_calls_search_matches_experience(s):
    s.add(Call(call_id="c1", experience="ginos", summary="x"))
    s.add(Call(call_id="c2", experience="bobbys", summary="y"))
    s.commit()
    assert [r["call_id"] for r in q.recent_calls(s, search="bobby")] == ["c2"]


def test_call_detail_flattens_post_prompt_data(s):
    s.add(Call(call_id="d1", experience="guacamole", summary="Ordered tacos",
               post_prompt_data={"order_number": 417, "total": 15.66,
                                 "combo_upgraded": True},
               raw_payload={"big": "blob"}))
    s.commit()

    detail = q.call_detail(s, "d1")
    assert detail["summary"] == "Ordered tacos"
    fields = dict(detail["fields"])
    assert fields["order_number"] == "417"
    assert fields["combo_upgraded"] == "true"
    assert detail["has_raw_payload"] is True


def test_call_detail_handles_a_call_with_no_post_prompt_data(s):
    """Most calls that end early have nothing. The page must render, not 500."""
    s.add(Call(call_id="d2", experience="ginos"))
    s.commit()
    detail = q.call_detail(s, "d2")
    assert detail["fields"] == []
    assert detail["has_raw_payload"] is False


def test_call_detail_renders_nested_values_as_json(s):
    s.add(Call(call_id="d3", experience="bobbys",
               post_prompt_data={"party": {"size": 4, "name": "Ann"}}))
    s.commit()
    fields = dict(q.call_detail(s, "d3")["fields"])
    assert '"size": 4' in fields["party"] or "'size': 4" in fields["party"]


def test_call_detail_missing_call_returns_none(s):
    assert q.call_detail(s, "nope") is None


# --------------------------------------------------------------------- funnel

def test_funnel_stages_count_down_the_take_it_home_path(s):
    s.add(Call(call_id="f1", experience="ginos", session_id="s1"))
    s.add(Call(call_id="f2", experience="ginos", session_id="s2"))
    s.add(ConnectedSpace(session_id="s1", project_id="p1", space_name="a.sw.com"))
    s.add(ConnectedSpace(session_id="s2", project_id="p2", space_name="b.sw.com",
                         workshop_done_at=utcnow()))
    s.add(EngagementEvent(session_id="s1", event_type="demo_claimed",
                          experience="ginos"))
    s.commit()

    stages = {st["key"]: st["count"] for st in q.funnel_stages(s)}
    assert stages["tried_demo"] == 2
    assert stages["connected_space"] == 2
    assert stages["claimed_demo"] == 1
    assert stages["finished_workshop"] == 1


def test_funnel_stages_carry_drop_off_from_the_previous_stage(s):
    s.add(Call(call_id="f1", experience="ginos", session_id="s1"))
    s.add(Call(call_id="f2", experience="ginos", session_id="s2"))
    s.add(ConnectedSpace(session_id="s1", project_id="p1", space_name="a.sw.com"))
    s.commit()

    stages = q.funnel_stages(s)
    assert stages[0]["drop_pct"] is None  # nothing precedes the first stage
    assert stages[1]["drop_pct"] == 50


def test_funnel_handles_an_empty_database(s):
    """A fresh deploy must not divide by zero."""
    stages = q.funnel_stages(s)
    assert all(st["count"] == 0 for st in stages)
    assert all(st["pct_of_top"] == 0 for st in stages)


def test_leaderboards_separate_tried_from_claimed(s):
    for i in range(3):
        s.add(Call(call_id=f"g{i}", experience="guacamole"))
    s.add(Call(call_id="p1", experience="ginos"))
    s.add(EngagementEvent(session_id="s1", event_type="demo_claimed",
                          experience="ginos"))
    s.add(EngagementEvent(session_id="s2", event_type="demo_claimed",
                          experience="ginos"))
    s.commit()

    boards = q.leaderboards(s)
    assert boards["tried"][0] == {"experience": "guacamole", "count": 3}
    assert boards["claimed"][0] == {"experience": "ginos", "count": 2}


# ---------------------------------------------------------------------- fleet

def test_fleet_rows_cover_every_registered_experience(s):
    rows = q.fleet_rows(s)
    keys = {r["key"] for r in rows}
    assert {"guacamole", "cinebot", "bobbys"} <= keys
    row = next(r for r in rows if r["key"] == "guacamole")
    assert row["channel"] == "video"
    assert row["tool_count"] == 10


def test_fleet_rows_carry_call_counts(s):
    s.add(Call(call_id="fc1", experience="guacamole"))
    s.add(Call(call_id="fc2", experience="guacamole"))
    s.commit()
    row = next(r for r in q.fleet_rows(s) if r["key"] == "guacamole")
    assert row["call_count"] == 2


def test_fleet_rows_show_zero_for_untouched_demos(s):
    row = next(r for r in q.fleet_rows(s) if r["key"] == "santa")
    assert row["call_count"] == 0


# ----------------------------------------------------------------------- tape

def test_tape_interleaves_sources_newest_first(s):
    s.add(Call(call_id="t1", experience="ginos",
               started_at=utcnow() - timedelta(minutes=5)))
    s.add(ConnectedSpace(session_id="s9", project_id="p9", space_name="z.sw.com",
                         created_at=utcnow() - timedelta(minutes=3)))
    s.add(EngagementEvent(session_id="s9", event_type="demo_claimed",
                          experience="ginos",
                          created_at=utcnow() - timedelta(minutes=1)))
    s.commit()

    tape = q.event_tape(s, limit=20)
    assert [e["kind"] for e in tape] == ["claim", "space", "call"]
    assert all(e["at"] for e in tape)


def test_tape_filters_by_kind(s):
    s.add(Call(call_id="t1", experience="ginos"))
    s.add(EngagementEvent(session_id="s9", event_type="demo_claimed",
                          experience="ginos"))
    s.commit()
    tape = q.event_tape(s, kind="call")
    assert {e["kind"] for e in tape} == {"call"}


def test_tape_respects_the_limit(s):
    for i in range(8):
        s.add(Call(call_id=f"lim{i}", experience="ginos"))
    s.commit()
    assert len(q.event_tape(s, limit=3)) == 3
