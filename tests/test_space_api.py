def _connect(client, monkeypatch, ok=True):
    from swx import creds as credsmod
    if ok:
        monkeypatch.setattr(credsmod, "validate", lambda c: None)
    return client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})


def test_connect_status_disconnect(client, monkeypatch):
    assert client.get("/api/space").json() == {"connected": False, "space": None}
    r = _connect(client, monkeypatch)
    assert r.status_code == 200
    assert r.json() == {"connected": True, "space": "demo.signalwire.com"}
    assert "tok" not in r.text
    assert client.get("/api/space").json()["connected"] is True
    client.post("/api/space/disconnect")
    assert client.get("/api/space").json()["connected"] is False


def test_connect_rejects_bad_creds(client, monkeypatch):
    from swx import creds as credsmod
    def bad(c): raise ValueError("SignalWire rejected these credentials.")
    monkeypatch.setattr(credsmod, "validate", bad)
    r = _connect(client, monkeypatch, ok=False)
    assert r.status_code == 400 and "rejected" in r.json()["detail"]


# ---- Pasting the Dashboard's env block (task 2) ----
#
# Fixtures are obviously fake: the token is `swapi_` + 36 x's, the project id
# is the all-zero UUID. No test here checks a token's shape (issue #679).

FAKE_TOKEN = "swapi_" + "x" * 36
FAKE_PROJECT = "00000000-0000-0000-0000-000000000000"
FAKE_SPACE = "example.signalwire.com"
FAKE_BLOCK = (f"SIGNALWIRE_SPACE={FAKE_SPACE}\n"
              f"SIGNALWIRE_PROJECT_ID={FAKE_PROJECT}\n"
              f"SIGNALWIRE_API_TOKEN={FAKE_TOKEN}\n")


def _captured_connect(client, monkeypatch, payload):
    """POST /connect with validate() stubbed, returning (response, creds seen
    by validate) so the test can assert on what the server assembled."""
    from swx import creds as credsmod
    seen = {}

    def capture(c):
        seen.update(c)

    monkeypatch.setattr(credsmod, "validate", capture)
    resp = client.post("/api/space/connect", json=payload)
    return resp, seen


def test_connect_with_block_only(client, monkeypatch):
    resp, seen = _captured_connect(client, monkeypatch, {"block": FAKE_BLOCK})
    assert resp.status_code == 200
    assert resp.json() == {"connected": True, "space": FAKE_SPACE}
    assert seen == {"space": FAKE_SPACE, "project_id": FAKE_PROJECT,
                    "token": FAKE_TOKEN}
    # The block is never echoed back to the visitor.
    assert FAKE_TOKEN not in resp.text
    assert client.get("/api/space").json()["connected"] is True


def test_explicit_field_beats_the_block(client, monkeypatch):
    resp, seen = _captured_connect(client, monkeypatch, {
        "block": FAKE_BLOCK,
        "project_id": "11111111-1111-1111-1111-111111111111"})
    assert resp.status_code == 200
    assert seen["project_id"] == "11111111-1111-1111-1111-111111111111"
    # The two fields the body left empty still come from the block.
    assert seen["space"] == FAKE_SPACE
    assert seen["token"] == FAKE_TOKEN


def test_block_that_parses_to_nothing_still_reports_the_missing_field(client, monkeypatch):
    resp, _seen = _captured_connect(client, monkeypatch, {"block": FAKE_TOKEN})
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "Space" in detail
    assert FAKE_TOKEN not in resp.text


def test_explicit_fields_alone_still_work_without_a_block(client, monkeypatch):
    resp, seen = _captured_connect(client, monkeypatch, {
        "space": FAKE_SPACE, "project_id": FAKE_PROJECT, "token": FAKE_TOKEN})
    assert resp.status_code == 200
    assert seen["token"] == FAKE_TOKEN
