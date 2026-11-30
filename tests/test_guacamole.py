import db as dbmod


def make_agent(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/g.db")
    from experiences.guacamole.agent import GuacamoleAgent
    return GuacamoleAgent()


def test_agent_identity(tmp_path):
    agent = make_agent(tmp_path)
    assert agent.get_name() == "guacamole"
    assert agent.route == "/agents/guacamole"


def test_all_ten_tools_render(tmp_path):
    agent = make_agent(tmp_path)
    swml = agent._render_swml()
    for tool in ("add_item", "remove_item", "modify_quantity", "review_order",
                 "finalize_order", "process_payment", "complete_order",
                 "cancel_order", "new_order", "upgrade_to_combo"):
        assert tool in swml
    assert "max_duration" in swml


def test_steps_and_wait_file(tmp_path):
    agent = make_agent(tmp_path)
    swml = agent._render_swml()
    for step in ("greeting", "taking_order", "confirming_order",
                 "payment_processing", "order_complete"):
        assert step in swml
    assert "/static/guacamole/keyspressing.mp3" in swml
    assert "briankwest" not in swml


def test_video_urls_are_showcase_static(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_URL", "https://show.example.com")
    agent = make_agent(tmp_path)
    agent.on_swml_request({"call": {"call_id": "g-1"}}, "/agents/guacamole")
    swml = agent._render_swml()
    assert "https://show.example.com/static/guacamole/sigmond_cc_idle.mp4" in swml


def test_call_row_recorded(tmp_path):
    from models import Call
    agent = make_agent(tmp_path)
    agent.record_call_start({"call": {"call_id": "g-9"},
                             "vars": {"userVariables": {}}})
    s = dbmod.SessionLocal()
    try:
        assert s.query(Call).filter_by(call_id="g-9").one().experience == "guacamole"
    finally:
        s.close()


def test_tfidf_matcher_is_actually_available():
    # The menu matcher is TF-IDF/cosine over the menu corpus. It is gated on
    # HAS_SKLEARN, and when sklearn is absent the agent silently falls back to
    # a crude fuzzy scorer that cross-matches across categories ("big tacos"
    # -> "Large Drink"). scikit-learn/numpy were missing from requirements.txt,
    # so the fallback was what actually ran in production.
    from experiences.guacamole.agent import HAS_SKLEARN
    assert HAS_SKLEARN, "scikit-learn/numpy must be installed; see requirements.txt"


def test_tfidf_vectorizer_is_fitted(tmp_path):
    # Guards the other half: the import can succeed while _initialize_tfidf is
    # never reached, which leaves the same fuzzy fallback in charge.
    agent = make_agent(tmp_path)
    assert agent.vectorizer is not None
    assert agent.menu_vectors is not None
    # One row per menu item, so the combo-exclusion pass can index sku_map
    # against the similarity vector positionally.
    assert agent.menu_vectors.shape[0] == len(agent.sku_map)


def test_menu_endpoint_public(client):
    # Task 4/hosted-UI follow-up: the real ported app.js does
    # displayMenu(data.menu) (matching the original holyguacamole app.py,
    # which returned {"menu": MENU}), so the showcase endpoint must wrap
    # MENU under a "menu" key rather than returning the raw dict.
    body = client.get("/api/experiences/guacamole/menu").json()
    assert isinstance(body, dict) and "menu" in body
    menu = body["menu"]
    assert isinstance(menu, dict) and len(menu) > 3
    assert "tacos" in menu
