"""postpromptviewer: an in-shell iframe experience (Task 5). Unlike the
pure link-outs in test_linkouts.py, external_frame entries render as
in-shell hash-nav cards and mount inside the shell's own iframe rather
than opening a new tab -- the far end (postpromptviewer.signalwire.io)
has been verified to carry no X-Frame-Options/CSP that would block it."""


def test_postpromptviewer_registered_as_external_frame():
    from experiences.registry import get
    e = get("postpromptviewer")
    assert e is not None
    assert e["external_frame"] is True
    assert e["external_url"].startswith("https://postpromptviewer.signalwire.io")
    assert e["live"] is False and e.get("agent_factory") is None


def test_shell_exposes_external_frames(client):
    # The demo shell (rail + overview + mount point) is served at /experiences.
    r = client.get("/experiences")
    assert r.status_code == 200
    assert "SHOWCASE_EXTERNAL_FRAMES" in r.text
    assert "postpromptviewer" in r.text


def test_experience_redirect_still_works(client):
    r = client.get("/experiences/postpromptviewer", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert "postpromptviewer.signalwire.io" in r.headers["location"]


def test_overview_renders_external_frame_as_inshell_card(client):
    # It must render as a data-goto card (like a live demo/tour), not a
    # target="_blank" anchor like the plain link-outs (cabby, cinebot, workshop).
    from experiences.registry import get
    t = client.get("/experiences").text
    assert 'data-goto="postpromptviewer"' in t
    url = get("postpromptviewer")["external_url"]
    assert f'href="{url}" target="_blank"' not in t


def test_shell_js_mounts_external_frame_before_hosted_branch():
    from pathlib import Path
    import app as appmod
    js = (Path(appmod.__file__).parent / "web" / "shell.js").read_text()
    assert "SHOWCASE_EXTERNAL_FRAMES" in js
    # the external-frame branch must be checked (and returned from) before
    # the hosted-iframe branch, so a key present in both maps never falls
    # through to the wrong mount path.
    ext_idx = js.index("SHOWCASE_EXTERNAL_FRAMES || {}")
    hosted_idx = js.index("SHOWCASE_HOSTED_KEYS || []", js.index("async function show"))
    assert ext_idx < hosted_idx
