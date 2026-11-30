"""House-only experiences: the Sales Copilot runs on the app's own Space.

The copilot's SWML `connect`s to a peer agent at a same-space Call Fabric
address, so a copy minted on a visitor's own Space would hand them a call
whose far leg does not exist there. Rather than disabling the demo (which is
what `provisionable: False` used to do), it always mints on house creds.

Two distinctions are load-bearing here and are asserted below:
  - house_only (mint on our Space)  vs  provisionable: False (never mintable).
    Pathfinder still needs the latter: a browser leg would be a third party
    on a machine-to-machine call.
  - a house_only mint must never set an "in your space" claim, even for a
    visitor who HAS connected a space, because nothing landed in theirs.
"""
import pytest


@pytest.fixture
def house_client(tmp_path, monkeypatch):
    monkeypatch.delenv("SIGNALWIRE_SPACE_NAME", raising=False)
    monkeypatch.setenv("SIGNALWIRE_SPACE", "house")
    monkeypatch.setenv("SIGNALWIRE_PROJECT_ID", "house-proj")
    monkeypatch.setenv("SIGNALWIRE_TOKEN", "house-tok")
    monkeypatch.setenv("APP_URL", "https://showcase.example.com")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/app.db")
    monkeypatch.setenv("UTILITY_DB_PATH", f"{tmp_path}/v.db")
    monkeypatch.setenv("UTILITY_STATE_DB_PATH", f"{tmp_path}/vs.db")

    provisioned = []
    from swx import provision

    def fake_ensure(creds, key, settings, query=None):
        provisioned.append((key, creds))
        return {"resource_id": "r", "address_id": f"addr-{key}",
                "address": f"/public/showcase-{key}"}

    monkeypatch.setattr(provision, "ensure_handler", fake_ensure)
    monkeypatch.setattr(provision, "mint_guest_token",
                        lambda creds, addr: f"tok-{addr}")

    from fastapi.testclient import TestClient
    from app import create_server
    with TestClient(create_server().app, base_url="https://testserver") as c:
        yield c, provisioned



def _connect_space(client, monkeypatch):
    """Connect a visitor space the way the UI does, so the session is real
    rather than poked into the module-level STORE (which persists across
    tests in a process and made this order-dependent)."""
    from swx import creds as credsmod
    monkeypatch.setattr(credsmod, "validate", lambda c: None)
    r = client.post("/api/space/connect", json={
        "space": "visitor.signalwire.com", "project_id": "vis-proj",
        "token": "vis-tok"})
    assert r.status_code == 200, r.text


HOUSE = {"space": "house.signalwire.com",
         "project_id": "house-proj", "token": "house-tok"}


def test_copilot_is_dialable_anonymously(house_client):
    client, provisioned = house_client
    r = client.get("/api/token/sidecar")
    assert r.status_code == 200, r.text
    assert r.json()["token"] == "tok-addr-sidecar"


def test_far_leg_is_provisioned_before_the_token(house_client):
    """The SWML connects to showcase-sidecar_customer by address. If that
    peer is not provisioned first, the visitor gets a token for a call whose
    far leg cannot answer -- which is exactly how it was broken (the peer's
    handler still pointed at a long-dead tunnel)."""
    client, provisioned = house_client
    client.get("/api/token/sidecar")
    keys = [k for k, _creds in provisioned]
    assert "sidecar_customer" in keys, "far leg never provisioned"
    assert keys.index("sidecar_customer") < keys.index("sidecar"), (
        "peer must be provisioned before the experience it backs")


def test_mints_on_house_creds_even_when_a_space_is_connected(house_client, monkeypatch):
    """The whole point: a connected visitor still gets the working demo,
    on our Space, rather than a stranded call on theirs."""
    client, provisioned = house_client
    _connect_space(client, monkeypatch)
    provisioned.clear()          # ignore anything the connect flow provisioned

    r = client.get("/api/token/sidecar")
    assert r.status_code == 200, r.text
    for key, creds in provisioned:
        assert creds == HOUSE, f"{key} minted on visitor creds, not house"


def test_house_only_mint_never_claims_the_demo(house_client, monkeypatch):
    """"In your space" means the visitor's own space. A house_only run put
    nothing there, so no badge and no demo_claimed event."""
    client, _provisioned = house_client
    _connect_space(client, monkeypatch)

    assert client.get("/api/token/sidecar").status_code == 200

    import db as dbmod
    from models import EngagementEvent
    s = dbmod.SessionLocal()
    try:
        claimed = s.query(EngagementEvent).filter_by(
            event_type="demo_claimed", experience="sidecar").count()
    finally:
        s.close()
    assert claimed == 0
    import sessions
    for _sid, rec in sessions.STORE._data.items():
        assert "sidecar" not in rec.get("claimed", [])


def test_pathfinder_stays_closed(house_client):
    """provisionable: False is a different flag and still means no token:
    a visitor leg would be a third party on a machine-to-machine call."""
    client, _provisioned = house_client
    assert client.get("/api/token/pathfinder").status_code == 503


def test_hidden_far_leg_is_not_directly_dialable(house_client):
    client, _provisioned = house_client
    assert client.get("/api/token/sidecar_customer").status_code == 503


def test_copilot_appears_enabled_in_the_rail(house_client):
    client, _provisioned = house_client
    items = {i["key"]: i
             for g in client.get("/api/nav").json()["groups"]
             for i in g["items"]}
    sidecar = items["sidecar"]
    assert not sidecar.get("disabled"), "copilot still greyed out in the rail"
    assert sidecar.get("href") == "/experiences#/sidecar"
    assert sidecar.get("note") == "runs on our Space"


def test_no_house_space_anonymous_is_caught_by_the_dependency(house_client, monkeypatch):
    """With no house space AND no visitor space, require_inbound_creds
    rejects before the endpoint body runs -- 403, already self-explaining."""
    client, _provisioned = house_client
    monkeypatch.setattr(client.app.state.settings, "sw_host", "")
    r = client.get("/api/token/sidecar")
    assert r.status_code == 403
    assert "Space" in r.json()["detail"]["error"]


def test_no_house_space_connected_visitor_is_caught_in_the_body(house_client, monkeypatch):
    """A connected visitor satisfies require_inbound_creds, so the house_only
    branch is what has to stop them. Without it they would mint on their own
    space and get a call whose far leg does not exist there."""
    client, provisioned = house_client
    _connect_space(client, monkeypatch)
    monkeypatch.setattr(client.app.state.settings, "sw_host", "")
    provisioned.clear()
    r = client.get("/api/token/sidecar")
    assert r.status_code == 503
    assert "Space" in r.json()["detail"]["error"]
    assert provisioned == [], "must not provision into the visitor's space"


def test_peer_address_reaches_the_agent_that_connects_to_it(house_client):
    """The resolved Call Fabric address must be handed to the agent, not
    guessed from the resource name.

    Real addresses carry a generated slug
    (/public/showcase-sidecar_customer-hygcb). The agent's fallback derives
    /public/showcase-sidecar_customer from the name, and on a space that has
    ever run the older provisioning path that guess RESOLVES -- to a stale
    duplicate. The call then connects to a handler that cannot answer, and
    nothing logs an error. So the mint has to publish the real address.
    """
    client, _provisioned = house_client
    from swx import provision
    provision.handler_registry.pop("sidecar_customer", None)

    assert client.get("/api/token/sidecar").status_code == 200

    reg = provision.handler_registry.get("sidecar_customer")
    assert reg, "peer address never published to the agent"
    agent = client.app.state.agents["sidecar"]
    assert agent._customer_destination() == reg["address"]


def test_agent_falls_back_only_when_nothing_is_published(house_client):
    """The name-derived fallback still exists so SWML render never raises,
    but it must lose to a published address."""
    client, _provisioned = house_client
    from swx import provision
    provision.handler_registry.pop("sidecar_customer", None)
    agent = client.app.state.agents["sidecar"]
    assert agent._customer_destination() == "/public/showcase-sidecar_customer"
