import pytest


class FakeWebhooks:
    def __init__(self, existing=None):
        self.existing = existing or []
        self.created = self.updated = None
        self.deleted = None
    def list(self, **params):
        return {"data": self.existing}
    def create(self, **kw):
        self.created = kw
        return {"id": "res-new"}
    def update(self, rid, **kw):
        self.updated = (rid, kw)
    def list_addresses(self, rid):
        return {"data": [{"id": "addr-1",
                          "channels": {"audio": "/x?a", "video": "/x?v"}}]}
    def delete(self, rid):
        self.deleted = rid


class FakeResources:
    def __init__(self):
        self.assigned = None
        self.raise_error = None
    def assign_phone_route(self, resource_id, **kw):
        if self.raise_error is not None:
            raise self.raise_error
        self.assigned = (resource_id, kw)


class FakePhoneNumbers:
    def __init__(self, numbers=None):
        self.numbers = numbers if numbers is not None else [
            {"id": "num-1", "number": "+15551234567"},
            {"id": "num-2", "number": "+15559876543"},
        ]
        self.last_filter = None
    def list(self, **params):
        self.last_filter = params.get("filter_number")
        if self.last_filter:
            return {"data": [n for n in self.numbers if n["number"] == self.last_filter]}
        return {"data": self.numbers}


class FakeClient:
    def __init__(self, existing=None, numbers=None):
        self.fabric = type("F", (), {})()
        self.fabric.swml_webhooks = FakeWebhooks(existing)
        self.fabric.resources = FakeResources()
        self.phone_numbers = FakePhoneNumbers(numbers)


def _settings():
    from config import Settings
    s = Settings.from_env()
    s.app_url = "https://show.example.com"
    return s


def test_authed_url_embeds_basic_auth():
    from swx.provision import authed_url
    s = _settings()
    s.swml_auth_user, s.swml_auth_password = "sw", "p w"
    url = authed_url(s, "/agents/ginos")
    assert url == "https://sw:p%20w@show.example.com/agents/ginos"


def test_authed_url_requires_app_url():
    from swx.provision import authed_url
    s = _settings()
    s.app_url = ""
    with pytest.raises(RuntimeError):
        authed_url(s, "/agents/ginos")


def test_handler_name_is_prefixed():
    """Fabric resources are namespaced showcase-{key} so this app's handlers
    can share a space with the standalone demo deployments without colliding."""
    from swx.provision import handler_name
    assert handler_name("dental") == "showcase-dental"


def test_find_webhook_ignores_an_unnamespaced_resource(monkeypatch):
    """The other half of the namespacing guarantee: a bare `dental` resource
    belonging to a standalone deployment must NOT be adopted as ours. Without
    this, ensure_handler would repoint someone else's resource at this app."""
    from swx import provision
    fake = FakeClient(existing=[{"id": "old", "display_name": "dental",
                                 "swml_webhook": {"primary_request_url": "https://theirs"}}])
    assert provision._find_webhook(fake, "showcase-dental") == (None, None)


class PagedWebhooks(FakeWebhooks):
    """A listing that spans more than one page, like every real space does.

    Mirrors the live `demo.signalwire.com` wire shape exactly: the
    collection is CURSOR-paginated, each response carries a
    `links.next` absolute URL, and asking for `page_number>0` WITHOUT the
    `page_token` from that link is rejected 422 `page_token_required_for_next_page`.
    The fake enforces that contract so a caller that tries to page by number
    alone fails here instead of in production.
    """

    def __init__(self, pages):
        super().__init__(existing=[h for page in pages for h in page])
        self.pages = pages
        self.list_calls = []

    def list(self, **params):
        self.list_calls.append(params)
        token = params.get("page_token")
        number = int(params.get("page_number") or 0)
        if number and not token:
            raise AssertionError(
                "paged by page_number without page_token: the real API answers "
                "422 page_token_required_for_next_page")
        index = int(token.split("-")[-1]) if token else 0
        body = {"data": self.pages[index]}
        if index + 1 < len(self.pages):
            body["links"] = {
                "next": "https://demo.signalwire.com/api/fabric/resources"
                        f"/swml_webhooks?page_number={index + 1}&page_size=50"
                        f"&page_token=PA-{index + 1}&type=swml_webhook"
            }
        return body


def _handler(rid, name, url="https://old"):
    return {"id": rid, "display_name": name,
            "swml_webhook": {"primary_request_url": url}}


def test_find_webhook_follows_pagination_to_a_later_page():
    """The listing is capped at 50 per page and a real space can hold well
    over 100 webhooks, so a handler is routinely NOT on page one. Reading only
    the first page would report it missing."""
    from swx import provision
    fake = FakeClient()
    fake.fabric.swml_webhooks = PagedWebhooks([
        [_handler("res-a", "showcase-guacamole")],
        [_handler("res-b", "showcase-cinebot", "https://theirs")],
    ])
    assert provision._find_webhook(fake, "showcase-cinebot") == (
        "res-b", "https://theirs")


def test_ensure_handler_does_not_duplicate_a_handler_from_a_later_page(monkeypatch):
    """The leak this bug actually caused. _find_webhook missed the existing
    resource, so ensure_handler took its create branch and minted a SECOND
    showcase-cinebot -- with a fresh address slug, stranding the first. It ran
    240 resources / 161 webhooks deep on the live space, 14 names duplicated."""
    from swx import provision
    s = _settings()
    fake = FakeClient()
    fake.fabric.swml_webhooks = PagedWebhooks([
        [_handler("res-a", "showcase-guacamole")],
        [_handler("res-b", "showcase-cinebot",
                  provision.authed_url(s, "/agents/cinebot"))],
    ])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.ensure_handler({"space": "s", "project_id": "p", "token": "t"},
                                   "cinebot", s)
    assert fake.fabric.swml_webhooks.created is None, (
        "created a duplicate of a handler that already existed on page 2")
    assert out["resource_id"] == "res-b"


def test_find_webhook_reads_every_page_then_stops():
    """Deliberate tradeoff: it does NOT early-exit on the first match.

    Stopping early would make the duplicate warning below depend on which page
    the stray happened to land on, and a stray on a later page is exactly the
    case that went unnoticed. 161 webhooks is 4 requests on a path that only
    runs at token-mint time, so completeness wins. It must still stop at the
    last page -- a walk that keeps re-requesting is how this becomes an
    outage."""
    from swx import provision
    fake = FakeClient()
    fake.fabric.swml_webhooks = PagedWebhooks([
        [_handler("res-a", "showcase-guacamole")],
        [_handler("res-b", "showcase-cinebot")],
    ])
    assert provision._find_webhook(fake, "showcase-guacamole")[0] == "res-a"
    assert len(fake.fabric.swml_webhooks.list_calls) == 2


def test_find_webhook_warns_when_a_name_is_duplicated(caplog):
    """Duplicates already exist on the live space (3x showcase-sidecar), so
    this cannot raise without taking every demo down. It picks the first match
    -- unchanged behaviour -- but says so, because a silent pick is what let
    the leak run unnoticed. Deleting the strays is an operator's call."""
    import logging
    from swx import provision
    fake = FakeClient()
    fake.fabric.swml_webhooks = PagedWebhooks([
        [_handler("res-new", "showcase-sidecar")],
        [_handler("res-old", "showcase-sidecar")],
    ])
    with caplog.at_level(logging.WARNING, logger="swx.provision"):
        assert provision._find_webhook(fake, "showcase-sidecar")[0] == "res-new"
    assert any("showcase-sidecar" in r.message and "res-old" in r.message
               for r in caplog.records), (
        f"no warning naming the duplicate ids: {[r.message for r in caplog.records]}")


def test_ensure_handler_creates_when_missing(monkeypatch):
    from swx import provision
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.ensure_handler({"space": "s", "project_id": "p", "token": "t"},
                                   "ginos", _settings())
    assert fake.fabric.swml_webhooks.created["name"] == "showcase-ginos"
    assert out["address"] == "/x?a"  # ginos is audio-only
    assert out["address_id"] == "addr-1"


def test_ensure_handler_updates_stale_url(monkeypatch):
    from swx import provision
    fake = FakeClient(existing=[{"id": "res-1", "display_name": "showcase-bobbys",
                                 "swml_webhook": {"primary_request_url": "https://old"}}])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.ensure_handler({"space": "s", "project_id": "p", "token": "t"},
                                   "bobbys", _settings())
    assert fake.fabric.swml_webhooks.updated[0] == "res-1"
    assert out["address"] == "/x?v"  # bobbys is video


def test_ensure_handler_noop_when_url_current(monkeypatch):
    """Idempotency: second call with a matching URL neither creates nor updates."""
    from swx import provision
    s = _settings()
    target = provision.authed_url(s, "/agents/ginos")
    fake = FakeClient(existing=[{"id": "res-1", "display_name": "showcase-ginos",
                                 "swml_webhook": {"primary_request_url": target}}])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.ensure_handler({"space": "s", "project_id": "p", "token": "t"}, "ginos", s)
    assert fake.fabric.swml_webhooks.created is None
    assert fake.fabric.swml_webhooks.updated is None
    assert out["resource_id"] == "res-1"


def test_list_numbers_maps_e164(monkeypatch):
    from swx import provision
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.list_numbers({"space": "s", "project_id": "p", "token": "t"})
    assert out == [{"e164": "+15551234567", "id": "num-1"},
                   {"e164": "+15559876543", "id": "num-2"}]


def test_assign_number_success(monkeypatch):
    from swx import provision
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.assign_number({"space": "s", "project_id": "p", "token": "t"},
                                  "ginos", "+15551234567", _settings())
    assert out["resource_id"] == "res-new"
    assert fake.fabric.resources.assigned[0] == "res-new"
    assert fake.fabric.resources.assigned[1]["phone_route_id"] == "num-1"
    assert fake.fabric.resources.assigned[1]["handler"] == "calling"


def test_assign_number_not_found(monkeypatch):
    from swx import provision
    fake = FakeClient(numbers=[])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    with pytest.raises(provision.NumberNotFoundError):
        provision.assign_number({"space": "s", "project_id": "p", "token": "t"},
                                "ginos", "+19999999999", _settings())


def test_assign_number_swallows_already_assigned(monkeypatch):
    from swx import provision
    from signalwire.rest._base import SignalWireRestError
    fake = FakeClient()
    fake.fabric.resources.raise_error = SignalWireRestError(409, "already assigned", "/x", "POST")
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.assign_number({"space": "s", "project_id": "p", "token": "t"},
                                  "ginos", "+15551234567", _settings())
    assert out["resource_id"] == "res-new"


def test_assign_number_reraises_other_errors(monkeypatch):
    from swx import provision
    from signalwire.rest._base import SignalWireRestError
    fake = FakeClient()
    fake.fabric.resources.raise_error = SignalWireRestError(500, "boom", "/x", "POST")
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    with pytest.raises(SignalWireRestError):
        provision.assign_number({"space": "s", "project_id": "p", "token": "t"},
                                "ginos", "+15551234567", _settings())


def test_provision_endpoint_requires_connection(client):
    r = client.post("/api/space/provision/ginos")
    assert r.status_code == 403
    assert r.json()["detail"] == {"needs_connected": True}


def test_numbers_endpoint_requires_connection(client):
    r = client.get("/api/space/numbers")
    assert r.status_code == 403
    assert r.json()["detail"] == {"needs_connected": True}


def test_assign_endpoint_requires_connection(client):
    r = client.post("/api/space/assign/ginos", json={"e164": "+15551234567"})
    assert r.status_code == 403
    assert r.json()["detail"] == {"needs_connected": True}


def _connect(client, monkeypatch):
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    client.post("/api/space/connect", json={
        "space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"})


def test_provision_endpoint_unknown_key_404(client, monkeypatch):
    _connect(client, monkeypatch)
    r = client.post("/api/space/provision/not-a-real-key")
    assert r.status_code == 404


def test_provision_endpoint_success(client, _app, monkeypatch):
    from swx import provision
    _app.state.settings.app_url = "https://show.example.com"
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/space/provision/ginos")
    assert r.status_code == 200
    body = r.json()
    assert body == {"resource_id": "res-new", "address": "/x?a", "name": "showcase-ginos"}
    assert "tok-1" not in r.text


def test_numbers_endpoint_success(client, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.get("/api/space/numbers")
    assert r.status_code == 200
    assert r.json() == {"numbers": [{"e164": "+15551234567", "id": "num-1"},
                                     {"e164": "+15559876543", "id": "num-2"}]}


def test_assign_endpoint_success(client, _app, monkeypatch):
    from swx import provision
    _app.state.settings.app_url = "https://show.example.com"
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/space/assign/ginos", json={"e164": "+15551234567"})
    assert r.status_code == 200
    assert r.json() == {"assigned": True, "e164": "+15551234567"}


def test_provision_endpoint_wraps_signalwire_error(client, monkeypatch):
    from swx import provision
    from signalwire.rest._base import SignalWireRestError

    def boom(creds):
        raise SignalWireRestError(401, {"secret_token": "tok-1", "message": "bad auth"}, "/x", "GET")
    _connect(client, monkeypatch)
    monkeypatch.setattr(provision, "client_for", boom)
    r = client.post("/api/space/provision/ginos")
    assert r.status_code == 502
    assert r.json()["detail"].startswith("SignalWire error:")
    assert "tok-1" not in r.text
    assert "bad auth" not in r.text


def test_assign_endpoint_number_not_found_is_400(client, _app, monkeypatch):
    from swx import provision
    _app.state.settings.app_url = "https://show.example.com"
    _connect(client, monkeypatch)
    fake = FakeClient()  # visitor does not own +15550000000
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/space/assign/ginos", json={"e164": "+15550000000"})
    assert r.status_code == 400
    assert "+15550000000" in r.json()["detail"]
    assert "tok-1" not in r.text


def test_remove_handler_deletes_existing(monkeypatch):
    from swx import provision
    fake = FakeClient(existing=[{"id": "res-1", "display_name": "showcase-ginos",
                                 "swml_webhook": {"primary_request_url": "https://old"}}])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.remove_handler({"space": "s", "project_id": "p", "token": "t"}, "ginos")
    assert out is True
    assert fake.fabric.swml_webhooks.deleted == "res-1"


def test_remove_handler_absent_is_idempotent_false(monkeypatch):
    from swx import provision
    fake = FakeClient()  # no existing showcase-ginos webhook
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.remove_handler({"space": "s", "project_id": "p", "token": "t"}, "ginos")
    assert out is False
    assert fake.fabric.swml_webhooks.deleted is None


def test_deprovision_endpoint_requires_connection(client):
    r = client.post("/api/space/deprovision/ginos")
    assert r.status_code == 403
    assert r.json()["detail"] == {"needs_connected": True}


def test_deprovision_endpoint_removed_true(client, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    fake = FakeClient(existing=[{"id": "res-1", "display_name": "showcase-ginos",
                                 "swml_webhook": {"primary_request_url": "https://old"}}])
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/space/deprovision/ginos")
    assert r.status_code == 200
    assert r.json() == {"removed": True, "name": "showcase-ginos"}


def test_deprovision_endpoint_removed_false_when_absent(client, monkeypatch):
    from swx import provision
    _connect(client, monkeypatch)
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.post("/api/space/deprovision/ginos")
    assert r.status_code == 200
    assert r.json() == {"removed": False, "name": "showcase-ginos"}


def test_deprovision_endpoint_unknown_key_404(client, monkeypatch):
    _connect(client, monkeypatch)
    r = client.post("/api/space/deprovision/not-a-real-key")
    assert r.status_code == 404


def test_provision_endpoint_409_on_unstable_host(client, _app, monkeypatch):
    _app.state.settings.app_url = "https://preview.trycloudflare.com"
    _connect(client, monkeypatch)
    r = client.post("/api/space/provision/ginos")
    assert r.status_code == 409
    assert r.json()["detail"] == "Provisioning is disabled on this temporary deployment."


def test_assign_endpoint_409_on_unstable_host(client, _app, monkeypatch):
    _app.state.settings.app_url = "https://preview.trycloudflare.com"
    _connect(client, monkeypatch)
    r = client.post("/api/space/assign/ginos", json={"e164": "+15551234567"})
    assert r.status_code == 409
    assert r.json()["detail"] == "Provisioning is disabled on this temporary deployment."


def test_connect_and_numbers_endpoints_still_allowed_on_unstable_host(client, _app, monkeypatch):
    """The stable-host gate only blocks provision/assign; connecting a space
    and browsing its numbers must keep working on any deployment."""
    from swx import provision
    _app.state.settings.app_url = "https://preview.trycloudflare.com"
    _connect(client, monkeypatch)
    assert client.get("/api/space").json()["connected"] is True
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    r = client.get("/api/space/numbers")
    assert r.status_code == 200


def test_provision_endpoint_runtime_error_is_static_502(client, monkeypatch):
    """Non-SignalWire failures (e.g. missing app_url) surface as a static 502,
    never a traceback and never the exception's own text."""
    from swx import provision
    _connect(client, monkeypatch)

    def boom(creds):
        raise RuntimeError("secret internal detail tok-1")
    monkeypatch.setattr(provision, "client_for", boom)
    r = client.post("/api/space/provision/ginos")
    assert r.status_code == 502
    assert r.json()["detail"] == "SignalWire error: provisioning failed"
    assert "tok-1" not in r.text
    assert "secret internal detail" not in r.text


def test_ensure_workshop_handler_names_resource_and_embeds_sid(monkeypatch):
    from swx import provision
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.ensure_workshop_handler(
        {"space": "s", "project_id": "p", "token": "t"}, "complete", _settings(), "sess-1")
    assert fake.fabric.swml_webhooks.created["name"] == "showcase-workshop-complete"
    assert "?sid=sess-1" in fake.fabric.swml_webhooks.created["primary_request_url"]
    assert out["address_id"] == "addr-1"


def test_ensure_workshop_handler_video_for_the_video_slug(monkeypatch):
    """The video CHANNEL slug resolves the video address.

    Complete Sigmond is three agents, and the bare `complete` slug is the
    inbound PSTN one -- preferring video for it would be
    wrong. The browser dials `complete-video`, and that is what must prefer
    video; matching on the literal "complete" would silently hand the browser
    ?channel=audio and re-black the avatar.
    """
    from swx import provision
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.ensure_workshop_handler(
        {"space": "s", "project_id": "p", "token": "t"}, "complete-video",
        _settings(), "sess-1")
    assert out["address"] == "/x?v"


def test_ensure_workshop_handler_audio_for_the_pstn_complete_slug(monkeypatch):
    """`complete` is the phone channel now; it must NOT prefer video."""
    from swx import provision
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.ensure_workshop_handler(
        {"space": "s", "project_id": "p", "token": "t"}, "complete",
        _settings(), "sess-1")
    assert out["address"] == "/x?a"


def test_ensure_workshop_handler_audio_for_other_slugs(monkeypatch):
    from swx import provision
    fake = FakeClient()
    monkeypatch.setattr(provision, "client_for", lambda c: fake)
    out = provision.ensure_workshop_handler(
        {"space": "s", "project_id": "p", "token": "t"}, "intro", _settings(), "sess-2")
    assert out["address"] == "/x?a"


def test_mint_guest_token_posts_and_returns_token(monkeypatch):
    from swx import provision

    captured = {}

    class FakeResp:
        status_code = 200
        def raise_for_status(self):
            pass
        def json(self):
            return {"token": "guest-tok-1"}

    def fake_post(url, json=None, auth=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        captured["auth"] = auth
        captured["timeout"] = timeout
        return FakeResp()

    monkeypatch.setattr(provision.requests, "post", fake_post)
    token = provision.mint_guest_token(
        {"space": "demo.signalwire.com", "project_id": "p-1", "token": "tok-1"}, "addr-1")
    assert token == "guest-tok-1"
    assert captured["url"] == "https://demo.signalwire.com/api/fabric/guests/tokens"
    assert captured["auth"] == ("p-1", "tok-1")
    assert captured["json"]["allowed_addresses"] == ["addr-1"]
    assert "expire_at" in captured["json"]
    assert captured["timeout"] == 15


# --- diagnosing a guest token that authenticates against the wrong host -----

def test_minting_logs_the_connection_host_the_token_points_at(monkeypatch, caplog):
    """Signed-in visitors get "Authentication service failed with status 401"
    from the SDK on every showcase app while anonymous visitors on the house
    space are fine.

    A guest token is a JWE whose PUBLIC header carries `ch` -- the connection
    host the SDK is supposed to reach. The house space mints ch=puc.signalwire
    .com. If a visitor's space mints a different ch and the SDK connects to its
    own default instead, auth fails exactly this way, for every app at once.

    Nothing recorded ch, so the two cases were indistinguishable from the
    server. Log it (header only: it is unencrypted and holds no secret).
    """
    import base64, json, logging
    from swx import provision

    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "dir", "enc": "A256GCM", "typ": "SAT",
                    "ch": "puc-eu.signalwire.com"}).encode()).rstrip(b"=").decode()
    fake = f"{header}.aaa.bbb.ccc.ddd"

    class _Resp:
        status_code = 200
        @staticmethod
        def raise_for_status(): pass
        @staticmethod
        def json(): return {"token": fake}

    monkeypatch.setattr(provision.requests, "post", lambda *a, **k: _Resp())
    with caplog.at_level(logging.INFO):
        out = provision.mint_guest_token(
            {"space": "attendee.signalwire.com", "project_id": "p", "token": "t"},
            "addr-1")

    assert out == fake
    assert "puc-eu.signalwire.com" in caplog.text      # the ch claim
    assert "attendee.signalwire.com" in caplog.text    # the space it came from
    # The API token and the minted token itself stay out of the log.
    assert fake not in caplog.text
    assert "'t'" not in caplog.text


def test_mint_logging_never_breaks_the_mint_on_an_odd_token(monkeypatch, caplog):
    """The diagnostic is best-effort: an opaque or malformed token must still
    be returned to the caller, not raise on the way out."""
    from swx import provision

    class _Resp:
        status_code = 200
        @staticmethod
        def raise_for_status(): pass
        @staticmethod
        def json(): return {"token": "not-a-jwe"}

    monkeypatch.setattr(provision.requests, "post", lambda *a, **k: _Resp())
    assert provision.mint_guest_token(
        {"space": "s.signalwire.com", "project_id": "p", "token": "t"},
        "addr-1") == "not-a-jwe"
