import re


def test_page_renders_both_stages(client):
    r = client.get("/experiences/order_desk")
    assert r.status_code == 200
    html = r.text
    assert 'data-demo="order_desk"' in html
    assert "data-chat-transcript" in html and "data-chat-composer" in html
    assert 'id="od-continue-voice"' in html and 'id="od-switch-chat"' in html
    assert 'id="od-thread"' in html
    assert "/static/chat-panel.js" in html and "/static/order_desk/app.js" in html
    assert "/static/showcase-call.js" in html


def test_partial_renders(client):
    r = client.get("/experiences/order_desk/partial")
    assert r.status_code == 200 and 'data-demo="order_desk"' in r.text


def test_module_contract():
    src = open("web/order_desk/app.js").read()
    assert 'window.SHOWCASE_DEMOS["order_desk"]' in src
    assert "destroy" in src and ".destroy()" in src
    assert "handoff_root" in src
    for needle in ("/start", "/end", "/root"):
        assert needle in src
    # The voice leg's own content: lookup_order emits no `say` action, so
    # without the post-call summary a voice leg renders as a bare badge.
    assert "/api/calls/latest" in src


def test_showcase_call_accepts_extra_user_variables():
    src = open("web/showcase-call.js").read()
    assert "opts.userVariables" in src
    assert re.search(r"connect\(\s*extraVars", src)
    # connect() is bound directly as the Connect button's click listener, so
    # a plain click invokes connect(mouseEvent); without this guard
    # Object.assign would copy the MouseEvent's own properties (isTrusted,
    # etc.) into userVariables for every demo.
    assert "extraVars instanceof Event" in src


def test_shell_loads_order_desk_module(client):
    r = client.get("/experiences")
    assert r.status_code == 200
    html = r.text
    assert "/static/chat-panel.js" in html
    assert "/static/order_desk/app.js" in html
