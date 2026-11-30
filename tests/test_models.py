import db as dbmod
from models import Call, EngagementEvent


def make_session(tmp_path):
    return dbmod.init_db(f"sqlite:///{tmp_path}/m.db")()


def test_call_json_fields(tmp_path):
    s = make_session(tmp_path)
    c = Call(call_id="c-1", experience="concierge",
             post_prompt_data={"industry": "retail"}, raw_payload={"k": 1})
    s.add(c); s.commit()
    assert s.query(Call).filter_by(call_id="c-1").one().post_prompt_data["industry"] == "retail"


def test_call_session_id_field(tmp_path):
    s = make_session(tmp_path)
    c = Call(call_id="c-2", experience="concierge", session_id="sess-abc")
    s.add(c); s.commit()
    assert s.query(Call).filter_by(call_id="c-2").one().session_id == "sess-abc"


def test_engagement_event_session_id_field(tmp_path):
    s = make_session(tmp_path)
    e = EngagementEvent(session_id="sess-xyz", event_type="demo_opened")
    s.add(e); s.commit()
    assert s.query(EngagementEvent).filter_by(event_type="demo_opened").one().session_id == "sess-xyz"


def test_postgres_url_normalized():
    assert dbmod.normalize_url("postgres://u:p@h/d") == "postgresql://u:p@h/d"
