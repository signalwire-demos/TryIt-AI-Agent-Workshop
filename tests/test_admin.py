"""Guarantees carried over from the single-page admin.

The console grew from one page to six, so the content these tests pinned now
lives on dedicated routes: calls on /admin/calls, the connected-space funnel on
/admin/funnel. The guarantees themselves are unchanged and still asserted --
including that a full project id never reaches the page.
"""


def test_admin_requires_basic_auth(client):
    assert client.get("/admin").status_code == 401


def test_admin_503_when_unconfigured(client):
    client.app.state.settings.admin_password = ""
    assert client.get("/admin", auth=("a@b.c", "x")).status_code == 503


def test_admin_503_when_email_unset(client):
    client.app.state.settings.admin_email = ""
    assert client.get("/admin", auth=("", "adminpw")).status_code == 503


def test_admin_renders_calls(client):
    import db as dbmod
    from models import Call
    s = dbmod.SessionLocal()
    s.add(Call(call_id="adm-1", experience="ginos", summary="Sums"))
    s.commit()
    s.close()
    r = client.get("/admin/calls", auth=("admin@sw.com", "adminpw"))
    assert r.status_code == 200
    assert "ginos" in r.text and "Sums" in r.text


def test_admin_renders_connected_space_funnel(client):
    # M13: the connected-spaces table + funnel counts, all derived from
    # existing tables (ConnectedSpace, EngagementEvent) -- no new models.
    import db as dbmod
    from models import ConnectedSpace, EngagementEvent, utcnow
    s = dbmod.SessionLocal()
    s.add(ConnectedSpace(session_id="sess-a", project_id="proj-aaaaaaaa",
                          space_name="acme.signalwire.com"))
    s.add(ConnectedSpace(session_id="sess-b", project_id="proj-bbbbbbbb",
                          space_name="beta.signalwire.com",
                          workshop_done_at=utcnow()))
    s.add(EngagementEvent(session_id="sess-c", event_type="demo_claimed",
                           experience="ginos"))
    s.add(EngagementEvent(session_id="sess-d", event_type="demo_claimed",
                           experience="ginos"))
    s.add(EngagementEvent(session_id="sess-e", event_type="demo_claimed",
                           experience="bobbys"))
    s.commit()
    s.close()

    r = client.get("/admin/funnel", auth=("admin@sw.com", "adminpw"))
    assert r.status_code == 200
    # funnel counts
    assert "Connected their own space" in r.text
    assert "Finished the workshop" in r.text
    # connected-spaces table: space names shown, project_id truncated
    assert "acme.signalwire.com" in r.text
    assert "beta.signalwire.com" in r.text
    assert "proj-aaaaaaaa" not in r.text
    # demo claims grouped by experience
    assert "ginos" in r.text
    assert "bobbys" in r.text
