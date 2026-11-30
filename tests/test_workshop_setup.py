import pytest


class FakeWebhooks:
    def __init__(self, existing=None):
        self.existing = existing or []
        self.created = self.updated = None
    def list(self):
        return {"data": self.existing}
    def create(self, **kw):
        self.created = kw
        return {"id": "res-new"}
    def update(self, rid, **kw):
        self.updated = (rid, kw)
    def list_addresses(self, rid):
        return {"data": [{"id": "addr-1",
                          "channels": {"audio": "/x?a", "video": "/x?v"}}]}


class FakeResources:
    def __init__(self):
        self.assigned = None
        self.raise_error = None
    def assign_phone_route(self, resource_id, **kw):
        if self.raise_error is not None:
            raise self.raise_error
        self.assigned = (resource_id, kw)


class FakePhoneNumbers:
    def __init__(self, numbers=None, search_results=None):
        self.numbers = numbers if numbers is not None else [
            {"id": "num-1", "number": "+15551234567"},
        ]
        self.search_results = search_results if search_results is not None else [
            {"e164": "+15550001111", "city": "Chicago", "region": "IL"},
        ]
        self.search_calls = []
        self.created = None
    def list(self, **params):
        filt = params.get("filter_number")
        if filt:
            return {"data": [n for n in self.numbers if n["number"] == filt]}
        return {"data": self.numbers}
    def search(self, **params):
        self.search_calls.append(params)
        if params.get("areacode") == "000":
            return {"data": []}
        return {"data": self.search_results}
    def create(self, **kw):
        self.created = kw
        num = {"id": "num-new", "number": kw["number"]}
        self.numbers.append(num)
        return num


class FakeClient:
    def __init__(self, existing=None, numbers=None, search_results=None):
        self.fabric = type("F", (), {})()
        self.fabric.swml_webhooks = FakeWebhooks(existing)
        self.fabric.resources = FakeResources()
        self.phone_numbers = FakePhoneNumbers(numbers, search_results)


def _settings(app):
    app.state.settings.app_url = "https://show.example.com"
    return app.state.settings


def _connect(client, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})


# ---------------------------------------------------------------------------
# 403 gating: every /api/setup endpoint that TOUCHES A SPACE requires a
# connected space. /api/setup/status is deliberately NOT in this list -- it
# reads the visitor's own session and never touches a space, and gating it made
# the workshop demand a login before a visitor could dial an agent inbound.
# ---------------------------------------------------------------------------

def test_setup_status_is_ungated(client):
    """Inbound calling rides the house space and needs no visitor credentials,
    so nothing on the path to placing an inbound call may 403. Anonymous
    visitors get empty setup state rather than a login prompt."""
    r = client.get("/api/setup/status")
    assert r.status_code == 200
    assert r.json() == {"setup": {}, "route": None}


@pytest.mark.parametrize("method,path,body", [
    ("get", "/api/setup/numbers", None),
    ("post", "/api/setup/search", {"area_code": "312"}),
    ("post", "/api/setup/select", {"phone_number": "+15550001111", "route": "hello"}),
    ("post", "/api/setup/route", {"route": "hello"}),
    ("post", "/api/setup/reset", None),
])
def test_setup_endpoints_require_connection(client, method, path, body):
    r = getattr(client, method)(path, json=body) if method == "post" else client.get(path)
    assert r.status_code == 403
    assert r.json()["detail"] == {"needs_connected": True}


# ---------------------------------------------------------------------------
# status / numbers / search
# ---------------------------------------------------------------------------

def test_status_returns_setup_and_route(client, _app, monkeypatch):
    _connect(client, monkeypatch)
    r = client.get("/api/setup/status")
    assert r.status_code == 200
    assert r.json() == {"setup": {}, "route": None}


def test_numbers_capped_at_three(client, _app, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    numbers = [{"id": f"n{i}", "number": f"+1555000000{i}"} for i in range(5)]
    fake = FakeClient(numbers=numbers)
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.get("/api/setup/numbers")
    assert r.status_code == 200
    assert len(r.json()["numbers"]) == 3


def test_search_returns_results_for_area_code(client, _app, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    fake = FakeClient(search_results=[
        {"e164": "+13125551111", "city": "Chicago", "region": "IL"}])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/setup/search", json={"area_code": "312"})
    assert r.status_code == 200
    body = r.json()
    assert body["fell_back"] is False
    assert body["numbers"][0]["phone_number"] == "+13125551111"
    assert fake.phone_numbers.search_calls[0]["areacode"] == "312"


def test_search_broadens_to_nationwide_when_area_code_empty(client, _app, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    fake = FakeClient(search_results=[
        {"e164": "+19995551111", "city": "", "region": "TX"}])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/setup/search", json={"area_code": "000"})
    assert r.status_code == 200
    body = r.json()
    assert body["fell_back"] is True
    assert len(body["numbers"]) == 1
    # first call scoped to the (empty) area code, second call broadened
    assert fake.phone_numbers.search_calls[0]["areacode"] == "000"
    assert "areacode" not in fake.phone_numbers.search_calls[1]


# ---------------------------------------------------------------------------
# select
# ---------------------------------------------------------------------------

def test_select_purchase_stores_setup(client, _app, monkeypatch):
    from swx import provision
    _settings(_app)
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/setup/select",
                     json={"phone_number": "+15559990000", "route": "hello"})
    assert r.status_code == 200
    body = r.json()
    assert body["setup"] == {"phone_number": "+15559990000", "route": "hello",
                              "resource_id": "res-new"}
    assert fake.phone_numbers.created == {"number": "+15559990000"}
    assert fake.fabric.swml_webhooks.created["name"] == "showcase-workshop-hello"
    assert fake.fabric.resources.assigned[0] == "res-new"

    # persisted on the session
    r2 = client.get("/api/setup/status")
    assert r2.json()["setup"]["phone_number"] == "+15559990000"
    assert r2.json()["route"] == "hello"


def test_select_existing_sid_stores_setup(client, _app, monkeypatch):
    from swx import provision
    _settings(_app)
    _connect(client, monkeypatch)
    fake = FakeClient(numbers=[{"id": "num-1", "number": "+15551234567"}])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/setup/select", json={"sid": "num-1", "route": "tool"})
    assert r.status_code == 200
    body = r.json()
    assert body["setup"]["phone_number"] == "+15551234567"
    assert body["setup"]["route"] == "tool"
    assert fake.phone_numbers.created is None  # configured existing, no purchase


def test_select_requires_sid_or_phone_number(client, _app, monkeypatch):
    _settings(_app)
    _connect(client, monkeypatch)
    r = client.post("/api/setup/select", json={"route": "hello"})
    assert r.status_code == 400


def test_select_accepts_agent_route_path(client, _app, monkeypatch):
    """The wizard posts the agent route path ("/hello"), not the bare slug."""
    from swx import provision
    _settings(_app)
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/setup/select",
                     json={"phone_number": "+15559990000", "route": "/hello"})
    assert r.status_code == 200
    assert r.json()["setup"]["route"] == "hello"


def test_select_rejects_unknown_route(client, _app, monkeypatch):
    _settings(_app)
    _connect(client, monkeypatch)
    r = client.post("/api/setup/select",
                     json={"phone_number": "+15559990000", "route": "not-a-slug"})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# route re-point
# ---------------------------------------------------------------------------

def test_route_repoints_calls_ensure_workshop_handler_with_new_slug(client, _app, monkeypatch):
    from swx import provision
    _settings(_app)
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    client.post("/api/setup/select",
                json={"phone_number": "+15559990000", "route": "hello"})

    calls = []
    real_ensure = provision.ensure_workshop_handler

    def spy(creds, slug, settings, session_id):
        calls.append(slug)
        return real_ensure(creds, slug, settings, session_id)
    monkeypatch.setattr(provision, "ensure_workshop_handler", spy)

    r = client.post("/api/setup/route", json={"route": "complete"})
    assert r.status_code == 200
    assert calls == ["complete"]
    assert r.json()["setup"]["route"] == "complete"
    assert r.json()["setup"]["phone_number"] == "+15559990000"


def test_route_requires_existing_setup(client, _app, monkeypatch):
    _settings(_app)
    _connect(client, monkeypatch)
    r = client.post("/api/setup/route", json={"route": "hello"})
    assert r.status_code == 400


def test_route_repoint_swallows_already_assigned(client, _app, monkeypatch):
    from swx import provision
    from signalwire.rest._base import SignalWireRestError
    _settings(_app)
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    client.post("/api/setup/select",
                json={"phone_number": "+15559990000", "route": "hello"})
    fake.fabric.resources.raise_error = SignalWireRestError(409, "already assigned", "/x", "POST")
    r = client.post("/api/setup/route", json={"route": "complete"})
    assert r.status_code == 200


# ---------------------------------------------------------------------------
# reset
# ---------------------------------------------------------------------------

def test_reset_clears_setup(client, _app, monkeypatch):
    from swx import provision
    _settings(_app)
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    client.post("/api/setup/select",
                json={"phone_number": "+15559990000", "route": "hello"})
    r = client.post("/api/setup/reset")
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    r2 = client.get("/api/setup/status")
    assert r2.json()["setup"] == {}
