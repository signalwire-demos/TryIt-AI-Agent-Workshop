"""The sidecar's summary arrives in its own frame, and must be persisted.

A live call (tests/test_sidecar_coach_liveness.py CAPTURED) ends with three
frames in this order:

    stop                 ts 1786050130950890   (no content)
    final                ts 1786050130951007   (no content)
    conversation_summary ts 2026-08-06T21:02:12.478818+00:00
                         content "Jordan Mills introduced himself as the caller."

Production `final` frames carry no `summary`. A sink that reads `summary` off
the `final` frame only would land every sidecar call in the admin console as
"No summary captured" with no post-prompt data, while the text sits in a
frame the DB sink ignored.

Note the ordering: the summary lands ~1.5s AFTER the row is already closed, so
persisting it has to update an ended row rather than assume an open one.
"""
import base64

import db as dbmod
from models import Call


def _auth_header(user="pp", password="pppw"):
    creds = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {creds}"}


def _post(client, call_id, event):
    return client.post(
        "/webhooks/sidecar/events",
        json={"call_info": {"call_id": call_id}, "sidecar_event": event},
        headers=_auth_header(),
    )


def _call(call_id):
    s = dbmod.SessionLocal()
    try:
        return s.query(Call).filter_by(call_id=call_id).one()
    finally:
        s.close()


def test_conversation_summary_frame_is_persisted(client):
    """The real end-of-call sequence, verbatim from a live call."""
    _post(client, "sc-sum-1", {"type": "start"})
    _post(client, "sc-sum-1", {"type": "stop", "ts": 1786050130950890})
    _post(client, "sc-sum-1", {"type": "final", "ts": 1786050130951007})
    resp = _post(client, "sc-sum-1", {
        "type": "conversation_summary",
        "ts": "2026-08-06T21:02:12.478818+00:00",
        "content": "Jordan Mills introduced himself as the caller.",
    })

    assert resp.status_code == 200
    call = _call("sc-sum-1")
    assert call.summary == "Jordan Mills introduced himself as the caller."


def test_summary_arriving_after_the_row_closed_does_not_reopen_it(client):
    """It lands ~1.5s after `final`, so the row is already ended."""
    _post(client, "sc-sum-2", {"type": "start"})
    _post(client, "sc-sum-2", {"type": "final"})
    ended_at = _call("sc-sum-2").ended_at
    assert ended_at is not None

    _post(client, "sc-sum-2", {"type": "conversation_summary",
                               "content": "Buyer pushed back on pricing."})

    call = _call("sc-sum-2")
    assert call.ended_at == ended_at, "the summary must not restamp the hangup time"
    assert call.summary == "Buyer pushed back on pricing."


def test_summary_gives_the_call_post_prompt_data(client):
    """Sidecar runs the `ai_sidecar` verb and has no post-prompt webhook, so
    this frame is the only end-of-call payload it will ever produce. Storing
    it is what puts a sidecar call on equal footing with an `ai` verb call in
    the admin console."""
    _post(client, "sc-sum-3", {"type": "start"})
    _post(client, "sc-sum-3", {"type": "final"})
    _post(client, "sc-sum-3", {"type": "conversation_summary",
                               "content": "Rep handled the ACME objection well."})

    call = _call("sc-sum-3")
    assert call.post_prompt_data, "sidecar calls must not read as 'no data'"
    assert call.post_prompt_data["summary"] == "Rep handled the ACME objection well."
    assert call.post_prompt_data["source"] == "sidecar.conversation_summary"


def test_a_summary_for_an_unseen_call_still_records_it(client):
    """Frames can arrive with no preceding `start` (restart, missed webhook).
    The existing stop/final path creates the row in that case; so must this."""
    _post(client, "sc-sum-4", {"type": "conversation_summary",
                               "content": "Standalone summary."})

    call = _call("sc-sum-4")
    assert call.experience == "sidecar"
    assert call.summary == "Standalone summary."


def test_an_empty_summary_frame_is_not_written(client):
    """A content-less frame must not overwrite a real summary with nothing."""
    _post(client, "sc-sum-5", {"type": "start"})
    _post(client, "sc-sum-5", {"type": "conversation_summary",
                               "content": "The real summary."})
    _post(client, "sc-sum-5", {"type": "conversation_summary", "content": ""})

    assert _call("sc-sum-5").summary == "The real summary."


def test_final_carrying_a_summary_still_works(client):
    """Older/flat wire shapes put it on `final`. That path stays supported."""
    _post(client, "sc-sum-6", {"type": "start"})
    _post(client, "sc-sum-6", {"type": "final", "summary": "From the final frame."})

    assert _call("sc-sum-6").summary == "From the final frame."
