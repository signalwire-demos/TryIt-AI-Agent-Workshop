"""Coffee Shop port (signalwire-demos/coffee-shop @ 4ec9916).

Pins the parts of the port that matter on a public, multi-visitor site: the
agent renders and registers upstream's seven tools, the catalog keeps
upstream's off-menu and confident-match behaviour, order state is per call
(no cross-visitor reads, bounded memory), the state route only returns the
call asked for, donate() never moves money, and the hosted page follows the
shared browser contract.
"""
import json
import re
import time
import uuid
from pathlib import Path

import pytest

import db as dbmod

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "web" / "apps" / "coffee_shop"

EXPECTED_TOOLS = {"get_name", "get_menu", "add_to_order", "remove_from_order",
                  "donate", "review_order", "place_order"}

SDK_TAG = ('<script src="https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js" '
           'integrity="sha384-R8RdFKLlJyUIOdefTJ/T6O7+QgBKhRkvB6bHJeYyBl64BZH4IyLkiezGj1Qf2GBz" '
           'crossorigin="anonymous"></script>')
BRIDGE_TAG = '<script src="/apps/_bridge.js"></script>'


@pytest.fixture
def agent(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/cs.db")
    from experiences.coffee_shop.agent import CoffeeShopAgent
    return CoffeeShopAgent()


@pytest.fixture
def fresh_state(monkeypatch):
    from experiences.coffee_shop import state
    monkeypatch.setattr(state, "_orders", {})
    monkeypatch.setattr(state, "_recent", {})
    return state


def _call(agent, tool, args, call_id):
    fn = agent._tool_registry.get_all_functions()[tool]
    return fn.handler(args, {"call_id": call_id, "global_data": {}})


def _cid():
    return f"cs-{uuid.uuid4()}"


# ── agent ─────────────────────────────────────────────────────────────────

def test_identity_route_and_cap(agent):
    assert agent.get_name() == "coffee_shop"
    assert agent.route == "/agents/coffee_shop"
    swml = agent._render_swml()
    assert "max_duration" in swml


def test_swml_renders_with_the_seven_tools(agent):
    doc = json.loads(agent._render_swml())
    main = doc["sections"]["main"]
    ai = next(v["ai"] for v in main if "ai" in v)
    names = {f["function"] for f in ai["SWAIG"]["functions"]}
    assert EXPECTED_TOOLS <= names
    assert set(agent._tool_registry.get_all_functions()) == EXPECTED_TOOLS
    # Upstream hangs up when the AI session ends rather than leaving the line open.
    assert any("hangup" in v for v in main[main.index(next(v for v in main if "ai" in v)) + 1:])
    # The shared brand guardrails are in the prompt.
    assert "SignalWire context" in json.dumps(ai["prompt"])


def test_call_row_experience_is_coffee_shop(agent):
    from models import Call
    agent.record_call_start({"call": {"call_id": "cs-row-1"}, "vars": {}})
    s = dbmod.SessionLocal()
    try:
        assert s.query(Call).filter_by(call_id="cs-row-1").one().experience == "coffee_shop"
    finally:
        s.close()


def test_registry_entry():
    from experiences.registry import get
    e = get("coffee_shop")
    assert e["group"] == "AI agents at work"
    assert e["live"] is True and e["hosted_ui"] is True
    assert e["route"] == "/agents/coffee_shop"
    assert e["tool_count"] == len(EXPECTED_TOOLS)
    assert e["source_repo"] == "https://github.com/signalwire-demos/coffee-shop"
    assert e["external_url"] == "https://coffee-shop.signalwire.io"


# ── catalog (upstream's intent) ───────────────────────────────────────────

def test_off_menu_table_answers_instead_of_guessing():
    from experiences.coffee_shop import catalog
    # "iced coffee" must not partial-match Drip Coffee: it gets the written
    # answer, which offers Cold Brew.
    assert catalog.find_item("iced coffee") == (None, "off_menu")
    lack, instead = catalog.off_menu("iced coffee")
    assert lack == "iced coffee" and instead["name"] == "Cold Brew"
    assert catalog.off_menu("an americano")[1]["name"] == "Drip Coffee"
    # Nothing to offer: an honest no.
    assert catalog.off_menu("a sandwich") == ("sandwiches", None)
    # "cat food" offers the donation (Water), not the Cat Paw Cookie.
    assert catalog.is_donation(catalog.off_menu("cat food")[1])
    # Exact matches still win over the table.
    assert catalog.find_item("latte") == (catalog.find_item("Latte")[0], "exact")
    assert catalog.find_item("water")[1] == "exact"


def test_confident_match_is_downgraded_to_confirm():
    from experiences.coffee_shop import catalog
    item, conf = catalog.find_item("pumpkin spice latte")
    assert item["name"] == "Latte" and conf == "fuzzy"
    # One extra size word is fine: that is an order, not a different drink.
    item, conf = catalog.find_item("large latte")
    assert item["name"] == "Latte" and conf == "partial"


def test_agent_refuses_off_menu_and_fuzzy_without_touching_the_ticket(agent, fresh_state):
    cid = _cid()
    r = _call(agent, "add_to_order", {"drink": "iced coffee"}, cid)
    assert "Cold Brew" in r.response
    r = _call(agent, "add_to_order", {"drink": "pumpkin spice latte", "size": "large"}, cid)
    assert r.response.startswith("Just to check")
    assert fresh_state.get(cid)["items"] == []


def test_add_prices_by_size_and_place_is_idempotent(agent, fresh_state):
    cid = _cid()
    r = _call(agent, "add_to_order", {"drink": "Latte", "size": "large"}, cid)
    assert "$5.35" in r.response
    first = _call(agent, "place_order", {"name": "Sam"}, cid).response
    again = _call(agent, "place_order", {"name": "Sam"}, cid).response
    number = fresh_state.get(cid)["order_number"]
    assert number in first and number in again and "already in" in again


# ── per-call state ────────────────────────────────────────────────────────

def test_two_calls_never_see_each_others_orders(agent, fresh_state):
    a, b = _cid(), _cid()
    _call(agent, "add_to_order", {"drink": "Latte", "size": "small"}, a)
    _call(agent, "add_to_order", {"drink": "Blueberry Muffin"}, b)
    _call(agent, "get_name", {"name": "Alice"}, a)
    assert [i["name"] for i in fresh_state.get(a)["items"]] == ["Latte"]
    assert [i["name"] for i in fresh_state.get(b)["items"]] == ["Blueberry Muffin"]
    assert fresh_state.get(b).get("customer") is None
    # review_order on b reads b's ticket only.
    assert "Latte" not in _call(agent, "review_order", {}, b).response


def test_user_event_carries_only_this_calls_order(agent, fresh_state):
    a, b = _cid(), _cid()
    _call(agent, "add_to_order", {"drink": "Cinnamon Roll"}, b)
    r = _call(agent, "add_to_order", {"drink": "Almond Croissant"}, a)
    events = [v["user_event"]["event"]
              for act in r.to_dict()["action"] if "SWML" in act
              for v in act["SWML"]["sections"]["main"] if "user_event" in v]
    tool_ev = next(e for e in events if e.get("type") == "tool")
    assert tool_ev["call_id"] == a
    assert [i["name"] for i in tool_ev["order"]["items"]] == ["Almond Croissant"]


def test_old_calls_are_evicted_and_memory_is_bounded(fresh_state, monkeypatch):
    from experiences.coffee_shop import catalog
    monkeypatch.setattr(fresh_state, "MAX_CALLS", 3)
    muffin = next(i for i in catalog.CATALOG if i["name"] == "Blueberry Muffin")
    ids = [_cid() for _ in range(6)]
    for cid in ids:
        fresh_state.add_item(cid, muffin, 1, "")
        fresh_state.remember(cid, "sig", "spoken")
        time.sleep(0.002)
    fresh_state.get("anything")  # reads prune too
    assert len(fresh_state._orders) <= 3
    assert set(fresh_state._orders) == set(ids[-3:])
    assert set(fresh_state._recent) <= set(fresh_state._orders)
    # Idle past the TTL: dropped.
    for v in fresh_state._orders.values():
        v["ts"] -= fresh_state.TTL + 1
    fresh_state.get("anything")
    assert fresh_state._orders == {} and fresh_state._recent == {}


def test_reading_state_never_creates_it(fresh_state):
    from experiences.coffee_shop.agent import state_payload
    for _ in range(50):
        state_payload(_cid())
    assert fresh_state._orders == {}


# ── state route ───────────────────────────────────────────────────────────

def test_state_route_returns_only_the_requested_call(client, agent, fresh_state):
    a, b = _cid(), _cid()
    _call(agent, "add_to_order", {"drink": "Cold Brew", "size": "medium"}, a)
    _call(agent, "add_to_order", {"drink": "Cat Paw Cookie", "quantity": "2"}, b)

    r = client.get("/api/experiences/coffee_shop/state", params={"call_id": a})
    assert r.status_code == 200
    body = r.json()
    assert body["order"]["call_id"] == a
    assert [i["name"] for i in body["order"]["items"]] == ["Cold Brew"]
    assert "Cat Paw Cookie" not in json.dumps(body["order"])
    assert {t["name"] for t in body["tools"]} == EXPECTED_TOOLS
    assert len(body["catalog"]) == 10

    # No call id: catalog and tools, but never anybody's order.
    anon = client.get("/api/experiences/coffee_shop/state").json()["order"]
    assert anon["items"] == [] and anon["call_id"] is None and anon["history"] == []


def test_state_route_never_serves_the_shared_fallback_bucket(client, agent, fresh_state):
    # A tool call with no call id lands in state's shared fallback bucket;
    # the route must not hand that to whoever asks for it by name.
    fn = agent._tool_registry.get_all_functions()["add_to_order"]
    fn.handler({"drink": "Latte", "size": "small"}, {})
    fallback = fresh_state.call_id_of(None)
    assert fresh_state.get(fallback)["items"]
    order = client.get("/api/experiences/coffee_shop/state",
                       params={"call_id": fallback}).json()["order"]
    assert order["items"] == [] and order["call_id"] is None


def test_state_route_rejects_oversized_call_ids(client):
    r = client.get("/api/experiences/coffee_shop/state", params={"call_id": "x" * 500})
    assert r.status_code == 422


# ── donate never moves money ──────────────────────────────────────────────

def test_donate_adds_a_ticket_line_and_nothing_else(agent, fresh_state):
    cid = _cid()
    r = _call(agent, "donate", {"amount": "20"}, cid)
    assert "$20.00" in r.response
    items = fresh_state.get(cid)["items"]
    assert items == [{"sku": "W1", "name": "Water", "price": 20.0, "qty": 1,
                      "options": "donation $20"}]
    # The only actions are global_data and user_event SWML: no pay verb, no
    # transfer, nothing that could collect a card.
    for act in r.to_dict().get("action", []):
        assert set(act) <= {"set_global_data", "SWML"}, act
        for verb in (act.get("SWML") or {}).get("sections", {}).get("main", []):
            assert set(verb) == {"user_event"}, verb


def test_donate_refuses_amounts_that_are_not_a_tier(agent, fresh_state):
    cid = _cid()
    r = _call(agent, "donate", {"amount": "15"}, cid)
    assert "cannot take $15" in r.response
    assert fresh_state.get(cid)["items"] == []


def test_no_payment_machinery_anywhere_in_the_port(agent):
    assert '"pay"' not in agent._render_swml()
    src = "".join((ROOT / "experiences" / "coffee_shop" / f).read_text()
                  for f in ("agent.py", "catalog.py", "state.py"))
    for needle in (".pay(", "add_pay", "stripe", "payment_connector", "card_number"):
        assert needle not in src.lower(), needle


# ── hosted page ───────────────────────────────────────────────────────────

def test_page_loads_exactly_the_shared_tags_in_order():
    html = (APP_DIR / "index.html").read_text()
    scripts = re.findall(r"<script\b[^>]*>\s*</script>", html)
    assert scripts == [SDK_TAG, BRIDGE_TAG, '<script src="app.js"></script>']
    assert html.count("@signalwire/js") == 1


def test_page_uses_the_tryit_endpoints_and_v4_contract():
    js = (APP_DIR / "app.js").read_text()
    assert "/api/token/coffee_shop" in js
    assert "/api/experiences/coffee_shop/state" in js
    assert "/get_token" not in js and "'/api/state" not in js
    assert "new SW.SignalWire(new SW.StaticCredentialProvider({ token: tokenData.token }))" in js
    assert "isConnected$" in js and "status$" in js and "remoteStream$" in js
    assert "client.dial(tokenData.address, {" in js
    assert "autoGainControl: false" in js
    assert "subscribe('user_event')" in js
    for banned in ("rootElement", "setInputVolume", "sessionStorage", "authenticate:"):
        assert banned not in js, banned


def test_page_has_no_deploy_footer_and_relative_assets():
    html = (APP_DIR / "index.html").read_text()
    assert "github.com" not in html and "/api/version" not in html and "build " not in html
    assert 'href="styles.css"' in html and 'src="app.js"' in html
    assert 'href="/styles.css"' not in html and "?v=" not in html


def test_page_is_served_and_experience_redirects(client):
    r = client.get("/apps/coffee_shop/")
    assert r.status_code == 200 and "Coffee Shop" in r.text
    assert client.get("/apps/coffee_shop/app.js").status_code == 200
    assert client.get("/apps/coffee_shop/styles.css").status_code == 200
    r = client.get("/experiences/coffee_shop", follow_redirects=False)
    assert r.headers["location"] == "/apps/coffee_shop/"


def test_token_endpoint_exists_for_the_key(client):
    # Anonymous minting needs a house Space; with none configured the route
    # still exists and answers for this key (not 404).
    assert client.get("/api/token/coffee_shop").status_code != 404
