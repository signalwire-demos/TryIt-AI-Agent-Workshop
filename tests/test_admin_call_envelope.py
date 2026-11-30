"""The call inspector must show the whole payload, not half of it.

The post-prompt sink (routes/webhooks.py `_extract`) collapses a prose
post-prompt into `{"summary": ...}`, and the inspector skips `summary` because
it renders above. A field list built from `post_prompt_data` alone is
therefore empty for every agent whose post-prompt asks for prose (guacamole,
ginos, bobbys, concierge, most of the fleet), and the page would print "No
post-prompt data" above a Raw payload block holding the whole
`post_conversation` envelope.

These tests guarantee two things: the page never claims data is absent when it
is present, and the envelope (which space placed the call, which project,
which AI session) is shown without expanding raw JSON.
"""
from datetime import timedelta

import pytest

import admin.queries as q
import db as dbmod
from models import Call, ConnectedSpace, utcnow

AUTH = ("admin@sw.com", "adminpw")


@pytest.fixture
def s(client):
    session = dbmod.SessionLocal()
    yield session
    session.close()


# A real envelope, trimmed to the keys the inspector reads. Shape taken from
# a guacamole post-prompt.
ENVELOPE = {
    "project_id": "00000000-0000-4000-8000-000000000002",
    "space_id": "00000000-0000-4000-8000-000000000001",
    "content_type": "text/json",
    "content_disposition": "agent.summary",
    "conversation_type": "voice",
    "call_id": "00000000-0000-4000-8000-000000000004",
    "app_name": "swml app",
    "ai_session_id": "00000000-0000-4000-8000-000000000003",
    "action": "post_conversation",
    "call_log": [{"role": "system", "content": "..."}],
}


def _meta(detail):
    return dict(detail["meta"])


def test_envelope_metadata_is_surfaced_without_expanding_raw_json(s):
    s.add(Call(call_id="env-1", experience="guacamole",
               post_prompt_data={"summary": "Ordered a combo."},
               summary="Ordered a combo.",
               raw_payload=ENVELOPE,
               ended_at=utcnow()))
    s.commit()

    meta = _meta(q.call_detail(s, "env-1"))
    assert meta["Project"] == "00000000-0000-4000-8000-000000000002"
    assert meta["AI session"] == "00000000-0000-4000-8000-000000000003"
    assert meta["App"] == "swml app"
    assert meta["Channel"] == "voice"


def test_the_space_that_placed_the_call_is_named_not_just_uuided(s):
    """"Which space made this call" is the question the console is opened to
    answer. The envelope only carries a space UUID, but connected_spaces
    already maps project_id to the host the visitor typed in."""
    s.add(ConnectedSpace(session_id="sess-9",
                         project_id="00000000-0000-4000-8000-000000000002",
                         space_name="demo.signalwire.com"))
    s.add(Call(call_id="env-2", experience="guacamole", raw_payload=ENVELOPE,
               ended_at=utcnow()))
    s.commit()

    assert _meta(q.call_detail(s, "env-2"))["Space"] == "demo.signalwire.com"


def test_an_unrecognised_project_falls_back_to_the_space_uuid(s):
    """A call from a space nobody connected through the funnel still has to
    render something truthful rather than an empty row."""
    s.add(Call(call_id="env-3", experience="guacamole", raw_payload=ENVELOPE,
               ended_at=utcnow()))
    s.commit()

    assert _meta(q.call_detail(s, "env-3"))["Space"] == \
        "00000000-0000-4000-8000-000000000001"


def test_the_newest_connected_space_wins_for_a_reused_project(s):
    """project_id is not unique in connected_spaces: reconnects add rows."""
    s.add(ConnectedSpace(session_id="old", project_id="00000000-0000-4000-8000-000000000002",
                         space_name="old.signalwire.com",
                         created_at=utcnow() - timedelta(days=2)))
    s.add(ConnectedSpace(session_id="new", project_id="00000000-0000-4000-8000-000000000002",
                         space_name="new.signalwire.com", created_at=utcnow()))
    s.add(Call(call_id="env-4", experience="ginos", raw_payload=ENVELOPE,
               ended_at=utcnow()))
    s.commit()

    assert _meta(q.call_detail(s, "env-4"))["Space"] == "new.signalwire.com"


def test_a_call_with_no_envelope_reports_no_metadata_rather_than_blanks(s):
    s.add(Call(call_id="env-5", experience="sidecar", ended_at=utcnow()))
    s.commit()

    assert q.call_detail(s, "env-5")["meta"] == []


def test_the_bulky_call_log_is_not_promoted_into_the_metadata_row(s):
    """call_log is the entire transcript. It belongs in Raw payload, not in a
    summary strip meant to be read at a glance."""
    s.add(Call(call_id="env-6", experience="guacamole", raw_payload=ENVELOPE,
               ended_at=utcnow()))
    s.commit()

    meta = _meta(q.call_detail(s, "env-6"))
    assert "call_log" not in meta
    assert not any("system" in str(v) for v in meta.values())


# ------------------------------------------------------- honest empty states

def test_a_prose_post_prompt_is_not_reported_as_missing_data(s):
    """The defect verbatim: post_prompt_data present, page said there was none."""
    s.add(Call(call_id="state-1", experience="guacamole",
               summary="Ordered a combo.",
               post_prompt_data={"summary": "Ordered a combo."},
               raw_payload=ENVELOPE, ended_at=utcnow()))
    s.commit()

    detail = q.call_detail(s, "state-1")
    assert detail["fields"] == []          # nothing beyond the summary, still true
    assert detail["data_state"] == "summary_only"


def test_a_call_that_never_posted_a_post_prompt_says_so(s):
    s.add(Call(call_id="state-2", experience="ginos", ended_at=utcnow()))
    s.commit()

    assert q.call_detail(s, "state-2")["data_state"] == "none"


def test_structured_fields_are_reported_as_such(s):
    s.add(Call(call_id="state-3", experience="guacamole",
               post_prompt_data={"summary": "Ordered.", "order_number": "417"},
               ended_at=utcnow()))
    s.commit()

    detail = q.call_detail(s, "state-3")
    assert detail["data_state"] == "fields"
    assert dict(detail["fields"])["order_number"] == "417"


def test_the_page_no_longer_claims_data_is_absent_when_it_is_present(client):
    """End to end through the rendered page, because the wrong sentence lived
    in the template, not the query."""
    s = dbmod.SessionLocal()
    try:
        s.add(Call(call_id="page-1", experience="guacamole",
                   summary="Ordered a combo.",
                   post_prompt_data={"summary": "Ordered a combo."},
                   raw_payload=ENVELOPE, ended_at=utcnow()))
        s.commit()
    finally:
        s.close()

    body = client.get("/admin/calls?call_id=page-1", auth=AUTH).text
    assert "No post-prompt data" not in body
    assert "Calls that end before the agent finishes have none" not in body
    # And the envelope is on the page without expanding the raw JSON block.
    assert "00000000-0000-4000-8000-000000000003" in body
