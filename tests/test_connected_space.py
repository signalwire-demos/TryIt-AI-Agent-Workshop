def test_connect_writes_connected_space(client, monkeypatch):
    monkeypatch.setattr("swx.creds.validate", lambda c: None)
    resp = client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "proj-1", "token": "tok"})
    assert resp.status_code == 200
    import db
    from models import ConnectedSpace
    s = db.SessionLocal()
    rows = s.query(ConnectedSpace).filter_by(project_id="proj-1").all()
    s.close()
    assert len(rows) == 1 and rows[0].space_name == "demo.signalwire.com"


def test_connect_is_idempotent_per_session(client, monkeypatch):
    monkeypatch.setattr("swx.creds.validate", lambda c: None)
    for _ in range(2):
        client.post("/api/space/connect", json={
            "space": "demo.signalwire.com", "project_id": "proj-1", "token": "tok"})
    import db
    from models import ConnectedSpace
    s = db.SessionLocal()
    n = s.query(ConnectedSpace).count()
    s.close()
    assert n == 1


def test_connect_does_not_persist_token(client, monkeypatch):
    monkeypatch.setattr("swx.creds.validate", lambda c: None)
    resp = client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "proj-2", "token": "super-secret-tok"})
    assert resp.status_code == 200
    import db
    from models import ConnectedSpace
    s = db.SessionLocal()
    row = s.query(ConnectedSpace).filter_by(project_id="proj-2").first()
    s.close()
    assert not hasattr(row, "token")
    assert "super-secret-tok" not in {c.name for c in ConnectedSpace.__table__.columns}
