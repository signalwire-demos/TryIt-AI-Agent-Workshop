"""Every demo starts for a logged-out visitor on the house space.

Each demo's own tests exercise only its own start path with its own
assumptions (mostly "visitor has connected a Space"), so a demo hard-gated on
a connected Space would pass them all while failing every anonymous visitor.
This file is the matrix that catches that: one row per registry entry,
started the way the page starts it, with house creds configured and NO
/api/space/connect.

How each entry is started is derived from its registry fields, not listed by
hand, so a new demo lands in the matrix automatically:

  live                        -> GET  /api/token/{key}    (browser dial)
  live + provisionable=False  -> POST /api/pathfinder/run (outbound run)
  chat                        -> POST /api/chat/{key}/start (text chat)
  spotlight / external_frame  -> nothing to start; the shell must render it
  hidden                      -> must be in NOT_STARTABLE with a reason

test_every_entry_is_covered fails for any entry that matches none of these,
so a demo can't quietly fall out of the matrix.

SignalWire is mocked one layer below provision.ensure_handler (client_for +
_ensure_handler_with_client), so the real handler naming and URL building
still run; guest-token minting, the Pathfinder REST dial and the Chat API
create call are mocked at their own functions.
"""
import pytest

from experiences.registry import EXPERIENCES

HOUSE = {"space": "house.signalwire.com", "project_id": "house-p", "token": "house-t"}

# Entries a visitor can't start directly, each with the reason. Keep reasons
# specific: "hidden" alone is not a reason, it's the flag.
NOT_STARTABLE = {
    "qa_caller": "the live-QA caller bot; dialed out by the admin-gated "
                 "/admin/api/qa/run onto a demo, never started by a visitor",
    "concierge": "hidden from the menu; /api/token 503s hidden keys",
    "sidecar_customer": "the AI buyer, bridged server-side by the sidecar's "
                        "SWML connect; never dialed by a visitor",
    "pathfinder_ivr": "the phone tree Pathfinder dials; provisioned by "
                      "POST /api/pathfinder/run, never by a visitor",
    "workshop": "became the site landing page ('/') in M13; entry kept only "
                "so stale /experiences/workshop links 404",
}

# Outbound runs are special-cased per key: provisionable=False means "never
# mintable", and today the only thing such an entry can be started by is the
# Pathfinder driver. A second one needs its own start route added here.
RUN_ROUTES = {"pathfinder": ("/api/pathfinder/run", {"tree": "pharmacy"})}


def start_paths(entry: dict) -> list[str]:
    """How a visitor starts this entry, from its registry fields alone."""
    if entry.get("hidden"):
        return []
    paths = []
    if entry.get("live"):
        if entry.get("provisionable") is False:
            if entry["key"] in RUN_ROUTES:
                paths.append("run")
        else:
            paths.append("token")
    if entry.get("chat"):
        paths.append("chat")
    return paths


def is_linkout(entry: dict) -> bool:
    return (not entry.get("hidden") and not entry.get("live")
            and bool(entry.get("spotlight") or entry.get("external_frame"))
            and bool(entry.get("external_url")))


STARTS = [(e["key"], p) for e in EXPERIENCES for p in start_paths(e)]
LINKOUTS = [e["key"] for e in EXPERIENCES if is_linkout(e)]


def _entry(key):
    return next(e for e in EXPERIENCES if e["key"] == key)


# --- fixtures ----------------------------------------------------------------

@pytest.fixture
def house(client):
    s = client.app.state.settings
    s.sw_host, s.project_id, s.token = HOUSE["space"], HOUSE["project_id"], HOUSE["token"]
    assert s.house_creds == HOUSE
    return s


@pytest.fixture
def no_house(client):
    s = client.app.state.settings
    s.sw_host = s.project_id = s.token = ""
    assert s.house_creds is None
    return s


@pytest.fixture
def signalwire(monkeypatch):
    """Every SignalWire network edge a start path can reach, recorded."""
    from routes import pathfinder_api
    from swx import ai_chat, provision

    seen = {"creds": [], "handlers": [], "grants": [], "dials": [], "chats": []}

    def fake_client_for(creds):
        seen["creds"].append(creds)
        return object()

    def fake_ensure(client, name, target_url, prefer_video, allow_repoint=True):
        seen["handlers"].append({"name": name, "url": target_url})
        return {"resource_id": f"res-{name}", "address_id": f"addr-{name}",
                "address": f"/public/{name}"}

    def fake_mint(creds, address_id):
        seen["creds"].append(creds)
        seen["grants"].append(address_id)
        return "guest-token-123"

    def fake_dial(creds, navigator_url, target):
        seen["creds"].append(creds)
        seen["dials"].append({"url": navigator_url, "to": target})
        return {"id": "call-1"}

    def fake_chat_create(self, conv_id, config_url, *, timeout_s, reinit=False):
        seen["chats"].append({"conv_id": conv_id, "config_url": config_url})
        return ai_chat.CreateResult(status="created", initial_message="Hi there!")

    monkeypatch.setattr(provision, "client_for", fake_client_for)
    monkeypatch.setattr(provision, "_ensure_handler_with_client", fake_ensure)
    monkeypatch.setattr(provision, "mint_guest_token", fake_mint)
    monkeypatch.setattr(pathfinder_api, "_dial", fake_dial)
    monkeypatch.setattr(ai_chat.AIChatSession, "create", fake_chat_create)
    return seen


def _start(client, key, path):
    if path == "token":
        return client.get(f"/api/token/{key}")
    if path == "run":
        url, body = RUN_ROUTES[key]
        return client.post(url, json=body)
    if path == "chat":
        return client.post(f"/api/chat/{key}/start", json={})
    raise AssertionError(f"unknown start path {path!r}")


def _message(resp) -> str:
    """The human-readable sentence in an error response, wherever it lives."""
    detail = resp.json().get("detail")
    if isinstance(detail, str):
        return detail
    if isinstance(detail, dict):
        return detail.get("error") or detail.get("detail") or ""
    return ""


# --- the guard ---------------------------------------------------------------

def test_every_entry_is_covered():
    """A new registry entry must either start somewhere in this matrix, be a
    rendered link-out, or be listed in NOT_STARTABLE with a reason. Anything
    else is a demo nobody has checked works logged-out."""
    for e in EXPERIENCES:
        key = e["key"]
        covered = bool(start_paths(e)) or is_linkout(e)
        if key in NOT_STARTABLE:
            assert not covered, (
                f"{key} is startable now; drop it from NOT_STARTABLE so the "
                "matrix actually runs it")
            assert NOT_STARTABLE[key].strip(), key
        else:
            assert covered, (
                f"{key} has no anonymous start path this matrix recognises. "
                "Teach start_paths() how it starts, or add it to NOT_STARTABLE "
                "with the reason a visitor can't start it.")
    unknown = set(NOT_STARTABLE) - {e["key"] for e in EXPERIENCES}
    assert not unknown, f"NOT_STARTABLE names keys no longer in the registry: {unknown}"


def test_the_incident_demo_is_in_the_matrix():
    # The whole point of the file. If pathfinder ever drops out of STARTS
    # (renamed flag, new route), this matrix no longer guards the one demo
    # whose start path is an outbound run.
    assert ("pathfinder", "run") in STARTS
    assert len(STARTS) >= 10


# --- house creds, no connected Space: every demo starts ----------------------

@pytest.mark.parametrize("key,path", STARTS, ids=[f"{k}-{p}" for k, p in STARTS])
def test_demo_starts_on_house_creds_without_connecting(client, house, signalwire, key, path):
    import sessions
    r = _start(client, key, path)
    assert r.status_code == 200, f"{key} via {path}: {r.status_code} {r.text}"
    body = r.json()

    # Nobody connected: the session holds no visitor creds, and every call
    # that reached SignalWire went out on the house space.
    sid = client.cookies.get(sessions.COOKIE)
    assert sessions.STORE.get(sid)["sw_creds"] is None
    assert all(c == HOUSE for c in signalwire["creds"]), signalwire["creds"]

    if path == "token":
        # What the call widget dials with.
        assert isinstance(body["token"], str) and body["token"]
        assert body["address"].startswith("/public/showcase-"), body
        assert signalwire["handlers"][-1]["name"].endswith(key)
        assert signalwire["grants"], "no guest token was minted"
        entry = _entry(key)
        # A peer or transfer target that wasn't provisioned is a call that
        # starts and then strands (sidecar's buyer, concierge's handoffs).
        names = [h["name"] for h in signalwire["handlers"]]
        for peer in (*entry.get("peer_agents", ()), *entry.get("transfer_targets", ())):
            assert any(n.endswith(peer) for n in names), (peer, names)
    elif path == "run":
        # What the Pathfinder page polls with.
        assert body["job_id"].startswith("RUN-")
        assert body["space"] == "house"
        assert body["target"] and signalwire["dials"][0]["to"] == body["target"]
        poll = client.get(f"/api/pathfinder/run/{body['job_id']}")
        assert poll.status_code == 200, poll.text
    elif path == "chat":
        assert body["greeting"] == "Hi there!"
        assert body["conv_id"] and body["root"]
        assert signalwire["chats"][0]["config_url"].endswith(f"handoff={body['root']}")


# --- no house creds: a clear refusal, never a 500 ----------------------------

@pytest.mark.parametrize("key,path", STARTS, ids=[f"{k}-{p}" for k, p in STARTS])
def test_demo_refuses_clearly_without_house_creds(client, no_house, signalwire, key, path):
    r = _start(client, key, path)
    assert r.status_code in (403, 503), f"{key} via {path}: {r.status_code} {r.text}"
    msg = _message(r)
    # A sentence a visitor (or operator reading the network tab) can act on,
    # not a flag or a placeholder like "no token".
    assert len(msg) > 30 and " " in msg, f"{key} via {path}: {r.json()!r}"
    assert "SignalWire" in msg or "Space" in msg, msg
    # And nothing was attempted upstream on anyone's behalf.
    assert not any(signalwire[k] for k in ("creds", "handlers", "grants", "dials", "chats"))


# --- link-outs: nothing to start, but the shell must offer them --------------

@pytest.mark.parametrize("key", LINKOUTS, ids=LINKOUTS)
def test_linkout_renders_for_anonymous_visitor(client, key):
    entry = _entry(key)
    items = {i["key"]: i for g in client.get("/api/nav").json()["groups"]
             for i in g["items"]}
    assert key in items, f"{key} missing from the drawer"
    assert items[key]["href"], items[key]
    if entry.get("external_frame"):
        # The shell frames it from SHOWCASE_EXTERNAL_FRAMES.
        r = client.get("/experiences")
        assert r.status_code == 200
        assert entry["external_url"] in r.text
    else:
        r = client.get(f"/experiences/{key}/partial")
        assert r.status_code == 200, r.text
        assert entry["source_repo"] in r.text or entry["external_url"] in r.text
