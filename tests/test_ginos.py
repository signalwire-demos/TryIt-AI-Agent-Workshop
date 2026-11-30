import db as dbmod


def make_agent(tmp_path):
    dbmod.init_db(f"sqlite:///{tmp_path}/gp.db")
    from experiences.ginos.agent import GinosAgent
    return GinosAgent()


def test_identity_and_cap(tmp_path):
    agent = make_agent(tmp_path)
    assert agent.get_name() == "ginos" and agent.route == "/agents/ginos"
    assert "max_duration" in agent._render_swml()


def test_thirteen_steps_render(tmp_path):
    swml = make_agent(tmp_path)._render_swml()
    for step in ("greeting", "choose_crust", "choose_bake", "choose_sauce",
                 "choose_sauce_amount", "choose_cheese", "choose_cheese_amount",
                 "add_toppings", "add_finishes", "confirming_pizza",
                 "ordering_sides", "payment", "order_complete"):
        assert step in swml


def test_key_tools_and_wait_file(tmp_path):
    swml = make_agent(tmp_path)._render_swml()
    for tool in ("start_pizza", "order_specialty", "add_topping",
                 "done_with_pizza", "finalize_order", "process_payment"):
        assert tool in swml
    assert "/static/ginos/keyspressing.mp3" in swml


def test_call_row_experience_is_ginos(tmp_path):
    from models import Call
    agent = make_agent(tmp_path)
    agent.record_call_start({"call": {"call_id": "gp-1"}, "vars": {}})
    s = dbmod.SessionLocal()
    try:
        assert s.query(Call).filter_by(call_id="gp-1").one().experience == "ginos"
    finally:
        s.close()


def test_menu_endpoint(client):
    assert client.get("/api/experiences/ginos/menu").status_code == 200


def test_no_on_summary_file_writes(tmp_path):
    import inspect
    from experiences.ginos import agent as mod
    assert "on_summary" not in inspect.getsource(mod)
