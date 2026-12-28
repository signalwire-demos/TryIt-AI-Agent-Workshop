"""Santa demo, ported from signalwire-demos and hosted in-app (Phase 6).

Santa is a video-avatar agent with three tools and a gift search that falls
back to a built-in catalog when RAPIDAPI_KEY is unset, so the demo runs with
no external key. It is served as a hosted_ui app (its real UI in an iframe)
and dials BYO via /api/token/santa.
"""
import re
from pathlib import Path

WEB = Path(__file__).parent.parent / "web"


def test_santa_registry_entry_is_hosted_live(_app):
    from experiences.registry import get
    e = get("santa")
    assert e["live"] is True
    assert e.get("hosted_ui") is True
    assert e["route"] == "/agents/santa"
    assert e["agent_factory"] is not None


def test_santa_agent_registers(_app):
    assert "santa" in _app.state.agents
    agent = _app.state.agents["santa"]
    assert agent.route == "/agents/santa"


def test_santa_agent_swml_has_max_duration_cap(_app):
    # showcase_setup() caps every agent at 300s; proves the mixin ran.
    swml = _app.state.agents["santa"]._render_swml()
    assert "300" in swml


def test_santa_hosted_ui_serves_real_page(client):
    r = client.get("/apps/santa/")
    assert r.status_code == 200
    assert "Santa" in r.text


def test_santa_appjs_rewired_to_byo_token(client):
    js = (WEB / "apps" / "santa" / "app.js").read_text()
    assert "/api/token/santa" in js
    assert "/get_token" not in js


def test_santa_index_includes_bridge(client):
    assert "/apps/_bridge.js" in (WEB / "apps" / "santa" / "index.html").read_text()


def test_santa_token_requires_connected_space(client):
    r = client.get("/api/token/santa")
    assert r.status_code == 403
    assert r.json()["detail"]["needs_connected"] is True


def test_santa_gift_search_falls_back_to_mock_without_key(monkeypatch):
    # No RAPIDAPI_KEY -> the built-in catalog answers, so the demo works
    # with no external dependency.
    monkeypatch.delenv("RAPIDAPI_KEY", raising=False)
    from experiences.santa.agent import SantaAgent
    agent = SantaAgent()
    products = agent._search_amazon_products("toys")
    assert isinstance(products, list) and len(products) > 0


def test_unmatched_query_placeholder_names_the_actual_gift(tmp_path, monkeypatch):
    """The mock catalog only keys on "lego" and "doll", so every other request
    hits the generic fallback. Its placeholder was labelled with the literal
    string "Gift", so a child who asked for a bike saw a card titled "Wonderful
    Bike" next to a red square reading "Gift"."""
    from urllib.parse import unquote
    monkeypatch.delenv("RAPIDAPI_KEY", raising=False)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/santa.db")
    import db as dbmod
    dbmod.init_db(f"sqlite:///{tmp_path}/santa.db")
    from experiences.santa.agent import SantaAgent

    products = SantaAgent()._get_mock_products("bike")
    assert len(products) == 1
    svg = unquote(products[0]["image"])
    assert ">Bike<" in svg, f"placeholder does not name the gift: {svg}"
    assert ">Gift<" not in svg, "still the generic 'Gift' placeholder label"


def _santa(monkeypatch, tmp_path, key="test-key"):
    monkeypatch.setenv("RAPIDAPI_KEY", key)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/santa.db")
    import db as dbmod
    dbmod.init_db(f"sqlite:///{tmp_path}/santa.db")
    from experiences.santa.agent import SantaAgent
    return SantaAgent()


def test_a_rejected_key_says_so_instead_of_failing_silently(monkeypatch, tmp_path, caplog):
    """A wrong, unsubscribed, or over-quota RapidAPI key answers 401/403. That
    hit `status_code == 200` -> False and fell straight through to the mock
    catalog, so a BROKEN key produced byte-identical behaviour to NO key: text
    placeholders, no error, nothing in any log. That makes the key untestable.
    Whoever set the key must be told the platform rejected it."""
    import logging, requests
    agent = _santa(monkeypatch, tmp_path)

    class _Rejected:
        status_code = 403
        text = '{"message":"You are not subscribed to this API."}'

    monkeypatch.setattr(requests, "get", lambda *a, **k: _Rejected())
    with caplog.at_level(logging.WARNING):
        products = agent._search_amazon_products("bike")

    # Still degrades to mocks: a live call must never crash over a bad key.
    assert len(products) == 1 and products[0]["title"] == "Wonderful Bike"
    assert "403" in caplog.text
    # Never log the key itself (same rule TMDBClient follows for request URLs).
    assert "test-key" not in caplog.text


def test_a_network_failure_says_so_instead_of_failing_silently(monkeypatch, tmp_path, caplog):
    """`except RequestException: pass` swallowed timeouts and DNS failures the
    same way. An operator watching a demo degrade needs the reason."""
    import logging, requests

    agent = _santa(monkeypatch, tmp_path)

    def _boom(*a, **k):
        raise requests.exceptions.Timeout("read timed out")

    monkeypatch.setattr(requests, "get", _boom)
    with caplog.at_level(logging.WARNING):
        products = agent._search_amazon_products("bike")

    assert len(products) == 1
    assert "timed out" in caplog.text.lower()


def test_rapidapi_host_env_var_is_actually_honoured(monkeypatch, tmp_path):
    """__init__ reads RAPIDAPI_HOST into self.rapidapi_host, but the request
    hardcoded the literal host in BOTH the URL and the x-rapidapi-host header,
    so the setting was dead config: overriding it changed nothing."""
    import requests
    monkeypatch.setenv("RAPIDAPI_HOST", "example-mirror.p.rapidapi.com")
    agent = _santa(monkeypatch, tmp_path)
    seen = {}

    class _Empty:
        status_code = 200
        @staticmethod
        def json(): return {"data": {"products": []}}

    def _capture(url, headers=None, params=None, timeout=None):
        seen["url"] = url
        seen["host"] = headers["x-rapidapi-host"]
        return _Empty()

    monkeypatch.setattr(requests, "get", _capture)
    agent._search_amazon_products("bike")

    assert seen["host"] == "example-mirror.p.rapidapi.com"
    assert seen["url"].startswith("https://example-mirror.p.rapidapi.com/")


def test_a_live_response_becomes_gift_cards_with_real_photos(monkeypatch, tmp_path):
    """The whole point of the key: real product photos instead of SVG text.
    Locks the response-shape contract the parser depends on, so a key can be
    validated without waiting for a live call."""
    import requests
    agent = _santa(monkeypatch, tmp_path)

    class _Ok:
        status_code = 200
        @staticmethod
        def json():
            return {"data": {"products": [
                # Filtered: over max_price ($100).
                {"product_title": "Gold Plated Bike", "product_price": "$1,299.00",
                 "product_photo": "https://m.media-amazon.com/images/I/lux.jpg",
                 "asin": "A1"},
                # Filtered: no photo, which is the one thing we need.
                {"product_title": "Mystery Bike", "product_price": "$50.00",
                 "product_photo": "", "asin": "A2"},
                {"product_title": "Kids Mountain Bike", "product_price": "$89.99",
                 "product_photo": "https://m.media-amazon.com/images/I/bike.jpg",
                 "product_star_rating": "4.6", "asin": "A3"},
            ]}}

    monkeypatch.setattr(requests, "get", lambda *a, **k: _Ok())
    products = agent._search_amazon_products("bike")

    assert len(products) == 1
    p = products[0]
    assert p["title"] == "Kids Mountain Bike"
    assert p["image"].startswith("https://")      # a real photo, not a data: URI
    assert p["url"] == "https://www.amazon.com/dp/A3"
    assert p["rating"] == "4.6"


def test_html_entities_in_live_titles_are_decoded(monkeypatch, tmp_path):
    """Real Amazon titles often contain `&amp;`. web/apps/santa/app.js:535
    assigns the title with `textContent`, which does NOT decode entities, so
    the card would read "Trade, Build &amp; Settle" -- and Santa speaks the
    title aloud, so the TTS would get the entity too. Only the live path
    shows this; mock titles are clean."""
    import requests
    agent = _santa(monkeypatch, tmp_path)

    class _Ok:
        status_code = 200
        @staticmethod
        def json():
            return {"data": {"products": [{
                "product_title": "CATAN Board Game Trade, Build &amp; Settle",
                "product_price": "$39.99",
                "product_photo": "https://m.media-amazon.com/images/I/catan.jpg",
                "product_description": "Build &amp; trade your way to victory",
                "asin": "A1"}]}}

    monkeypatch.setattr(requests, "get", lambda *a, **k: _Ok())
    p = agent._search_amazon_products("board game")[0]

    assert p["title"] == "CATAN Board Game Trade, Build & Settle"
    assert "&amp;" not in p["description"]


def test_an_unpriced_item_cannot_dodge_the_price_filter(monkeypatch, tmp_path):
    """Real listings can come back with product_price None. A guard like
    `if price_str and "$" in price_str` treats a missing price as nothing to
    check, so the item would skip the $10-$100 filter entirely and render as
    "Price not available". A demo that promises gifts
    under $100 must not show an item whose price it cannot verify."""
    import requests
    agent = _santa(monkeypatch, tmp_path)

    class _Ok:
        status_code = 200
        @staticmethod
        def json():
            return {"data": {"products": [
                {"product_title": "Magical Athlete Board Game", "product_price": None,
                 "product_photo": "https://m.media-amazon.com/images/I/ma.jpg", "asin": "A1"},
                {"product_title": "CATAN Board Game", "product_price": "$39.99",
                 "product_photo": "https://m.media-amazon.com/images/I/catan.jpg", "asin": "A2"},
            ]}}

    monkeypatch.setattr(requests, "get", lambda *a, **k: _Ok())
    products = agent._search_amazon_products("board game")

    assert [p["title"] for p in products] == ["CATAN Board Game"]
    assert not any(p["price"] == "Price not available" for p in products)


# --- upstream 2026-12-17 gift-search port (bb1706c) ------------------------
#
# A live call sat in ~12 s of silence on search_gifts (no fillers, a 10 s
# timeout) and then got the canned "Wonderful <query>" card.

def _live(n_cheap_at, total=48):
    """A RapidAPI-shaped response with `total` items, all over budget except
    one at index `n_cheap_at`."""
    items = [{"product_title": f"Deluxe Thing {i}", "product_price": "$500.00",
              "product_photo": f"https://m.media-amazon.com/{i}.jpg", "asin": f"X{i}"}
             for i in range(total)]
    items[n_cheap_at] = {"product_title": "Affordable Thing", "product_price": "$25.00",
                         "product_photo": "https://m.media-amazon.com/ok.jpg", "asin": "OK"}

    class _Ok:
        status_code = 200
        @staticmethod
        def json(): return {"data": {"products": items}}
    return _Ok()


def test_search_gifts_has_fillers(monkeypatch, tmp_path):
    fns = _santa(monkeypatch, tmp_path)._tool_registry.get_all_functions()
    swaig = fns["search_gifts"].to_swaig("https://x", include_auth=False)
    fillers = swaig.get("fillers") or {}
    assert fillers.get("en-US"), f"no en-US fillers on search_gifts: {swaig}"


def _event_source(agent, query="bike"):
    """Run the search_gifts tool and read `source` off its gifts_found event.
    Goes through the handler, not a helper, so it works on any version."""
    fns = agent._tool_registry.get_all_functions()
    m = re.search(r"'source': '(\w+)'", str(fns["search_gifts"].handler({"query": query}, {}).to_dict()))
    return m.group(1) if m else None


def test_search_scans_past_the_first_ten_results(monkeypatch, tmp_path):
    import requests
    agent = _santa(monkeypatch, tmp_path)
    monkeypatch.setattr(requests, "get", lambda *a, **k: _live(30))
    assert [p["title"] for p in agent._search_amazon_products("bike")] == ["Affordable Thing"]


def test_a_slow_first_attempt_is_retried_once(monkeypatch, tmp_path):
    import requests
    agent = _santa(monkeypatch, tmp_path)
    calls = []

    def _flaky(*a, timeout=None, **k):
        calls.append(timeout)
        if len(calls) == 1:
            raise requests.exceptions.Timeout("read timed out")
        return _live(0)

    monkeypatch.setattr(requests, "get", _flaky)
    products = agent._search_amazon_products("bike")
    assert [p["title"] for p in products] == ["Affordable Thing"]
    assert calls == [20, 20]


def test_two_failures_fall_back_to_mock(monkeypatch, tmp_path):
    import requests
    agent = _santa(monkeypatch, tmp_path)
    calls = []

    def _dead(*a, **k):
        calls.append(1)
        raise requests.exceptions.Timeout("read timed out")

    monkeypatch.setattr(requests, "get", _dead)
    products = agent._search_amazon_products("bike")
    assert len(calls) == 2
    assert products[0]["title"] == "Wonderful Bike"


def test_the_retry_is_charged_to_the_rapidapi_budget(monkeypatch, tmp_path):
    import api_budget, requests
    agent = _santa(monkeypatch, tmp_path)
    allowed = iter([True, False])          # first call allowed, retry refused
    monkeypatch.setattr(api_budget, "allow", lambda provider: next(allowed))
    calls = []

    def _dead(*a, **k):
        calls.append(1)
        raise requests.exceptions.Timeout("read timed out")

    monkeypatch.setattr(requests, "get", _dead)
    products = agent._search_amazon_products("bike")
    assert len(calls) == 1, "retried past a spent budget"
    assert products[0]["title"] == "Wonderful Bike"


def test_gifts_found_event_carries_the_source(monkeypatch, tmp_path):
    import requests
    agent = _santa(monkeypatch, tmp_path)

    monkeypatch.setattr(requests, "get", lambda *a, **k: _live(0))
    assert _event_source(agent) == "live"

    def _down(*a, **k):
        raise requests.exceptions.ConnectionError("down")
    monkeypatch.setattr(requests, "get", _down)
    assert _event_source(agent) == "mock"


def test_no_key_is_reported_as_mock(monkeypatch, tmp_path):
    assert _event_source(_santa(monkeypatch, tmp_path, key=""), "lego") == "mock"


# --- upstream 2026-11-17 child-safety port (0ddc09f, 94569ae) -------------
#
# Upstream's agent was told to "confirm you'll send the gift details to their
# parents" with no way to send anything, so it asked a child to read out a
# parent's phone number. These pin the fix so a later re-port cannot bring the
# old prompt back.

def _prompt(agent):
    return agent.get_prompt() if isinstance(agent.get_prompt(), str) else str(agent.get_prompt())


def test_prompt_never_promises_to_send_anything(monkeypatch, tmp_path):
    p = _prompt(_santa(monkeypatch, tmp_path))
    assert "send the gift details to their parents" not in p
    assert "NEVER ASK FOR CONTACT DETAILS" in p
    assert "STAY ON GIFTS" in p


def test_gift_search_does_not_ask_for_the_childs_age(monkeypatch, tmp_path):
    fns = _santa(monkeypatch, tmp_path)._tool_registry.get_all_functions()
    assert "child_age" not in str(fns["search_gifts"].parameters)


def test_misuse_tool_hangs_up_and_keeps_no_words(monkeypatch, tmp_path, caplog):
    fns = _santa(monkeypatch, tmp_path)._tool_registry.get_all_functions()
    assert "end_call_for_misuse" in fns
    result = fns["end_call_for_misuse"].handler({"signal": "harassment"}, {})
    actions = str(result.to_dict())
    assert "hangup" in actions
    assert "signal=harassment" in caplog.text


def test_santa_call_is_not_recorded(_app):
    swml = _app.state.agents["santa"]._render_swml()
    assert "record_call" not in swml


def test_post_prompt_is_the_abuse_check(_app):
    pp = _app.state.agents["santa"].get_post_prompt()
    assert '"abuse"' in pp or "abuse:" in pp
    assert "Do not guess the caller's age" in pp


def test_avatar_clips_carry_a_cache_buster(_app):
    # Upstream d35b744 re-encoded the clips; a URL-keyed cache would keep
    # serving the old 6 MB files to the media server without a new ?v=.
    agent = _app.state.agents["santa"]
    agent.on_swml_request({}, None)
    assert "santa_idle.mp4?v=" in agent._params["video_idle_file"]
    assert "santa_talking.mp4?v=" in agent._params["video_talking_file"]


def test_start_button_goes_through_the_age_gate():
    js = (WEB / "apps" / "santa" / "app.js").read_text()
    html = (WEB / "apps" / "santa" / "index.html").read_text()
    assert "addEventListener('click', requestCallWithConsent)" in js
    assert "addEventListener('click', startCall)" not in js
    assert 'id="ageGate"' in html and "hidden" in html.split('id="ageGate"')[1][:40]
    assert 'href="privacy.html"' in html
    assert (WEB / "apps" / "santa" / "privacy.html").exists()


def test_santa_never_requests_the_camera():
    # @signalwire/js rc: video:false sends nothing; receiveVideo:true still
    # brings in the avatar (the old client spelled that negotiateVideo).
    js = (WEB / "apps" / "santa" / "app.js").read_text()
    assert "video: true" not in js
    assert "video: false" in js and "receiveVideo: true" in js
    assert "getUserMedia" not in js
