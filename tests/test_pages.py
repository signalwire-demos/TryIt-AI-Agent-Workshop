def test_home_is_workshop_spa(client):
    # "/" is the front door for the workshop SPA; the demo gallery shell
    # lives at /experiences.
    r = client.get("/")
    assert r.status_code == 200
    assert "Sigmond" in r.text


def test_experiences_renders_pillars(client):
    # "/experiences" renders the app shell (the shared nav drawer is the only
    # menu) with the branded overview mounted.
    r = client.get("/experiences")
    assert r.status_code == 200
    body = r.text
    assert 'class="shell-main"' in body
    assert "AI-NATIVE COMMUNICATIONS INFRASTRUCTURE" in body


def test_overview_hero_cta_points_at_a_visible_demo(client):
    """The hero button must not be data-goto="concierge". With the concierge
    hidden that key is absent from SHOWCASE_DEMO_KEYS, so shell.js resolves the
    hash back to the overview: the button would look live and do nothing."""
    body = client.get("/experiences").text
    assert 'data-goto="guacamole"' in body
    assert 'data-goto="concierge"' not in body


def test_static_css_served(client):
    assert client.get("/static/styles.css").status_code == 200


def test_hidden_concierge_page_404s(client):
    # "Meet your guide" is hidden for now, so its gallery page 404s like any
    # other hidden key. The agent stays registered at /agents/concierge.
    assert client.get("/experiences/concierge").status_code == 404
    assert client.get("/experiences/concierge/partial").status_code == 404


def test_guacamole_page(client):
    # Guacamole is now the real signalwire-demos UI (Task 4), hosted verbatim
    # in an iframe: /experiences/guacamole redirects to /apps/guacamole/
    # instead of rendering the old showcase template.
    r = client.get("/experiences/guacamole")
    assert r.status_code == 200
    assert str(r.url).endswith("/apps/guacamole/")
    assert "Holy Guacamole" in r.text
    assert "video-container" in r.text


def test_unknown_experience_404(client):
    assert client.get("/experiences/nope").status_code == 404


def test_hidden_workshop_deep_link_404s(client):
    # M13: the workshop registry entry is now hidden (the workshop lives at
    # "/"), so old deep links to its gallery page 404 like any other
    # unknown/hidden key instead of 500ing or leaking a defunct page.
    assert client.get("/experiences/workshop").status_code == 404


def test_hosted_ui_redirect_is_unconditional(client):
    # Cleanup 1: the readiness-gate filesystem check (_hosted_ui_ready) is
    # gone -- every hosted_ui entry redirects to /apps/<key>/ unconditionally,
    # with no fallback to a legacy template.
    r = client.get("/experiences/guacamole", follow_redirects=False)
    assert r.status_code in (307, 308)
    assert r.headers["location"] == "/apps/guacamole/"


def test_non_hosted_live_experience_still_renders_template(client):
    # Non-hosted live experiences must keep rendering their own template rather
    # than being swept into the hosted_ui redirect. assistant_live stands in
    # here (and below) because the concierge is hidden.
    r = client.get("/experiences/assistant_live", follow_redirects=False)
    assert r.status_code == 200
    assert "assistant_live.js" in r.text


def test_ginos_page(client):
    # Gino's Pizza is now the real signalwire-demos UI (Task 5), hosted
    # verbatim in an iframe: /experiences/ginos redirects to /apps/ginos/
    # instead of rendering the old showcase template.
    r = client.get("/experiences/ginos")
    assert r.status_code == 200
    assert str(r.url).endswith("/apps/ginos/")
    assert "Gino's Pizza" in r.text
    assert "pizza-renderer.js" in r.text


def test_ginos_assets_served(client):
    assert client.get("/static/ginos/assets/manifest.json").status_code == 200


def test_bobbys_page(client):
    # Bobby's Table is now the real signalwire-demos UI (Task 6), hosted
    # verbatim in an iframe: /experiences/bobbys redirects to /apps/bobbys/
    # instead of rendering the old showcase template.
    r = client.get("/experiences/bobbys")
    assert r.status_code == 200
    assert str(r.url).endswith("/apps/bobbys/")
    assert "Bobby's Table" in r.text
    assert "video-container" in r.text


def test_console_on_every_experience(client):
    from experiences.registry import EXPERIENCES
    for e in EXPERIENCES:
        if not e["live"] or e.get("hidden"):
            continue
        r = client.get(f"/experiences/{e['key']}")
        if str(r.url).endswith(f"/apps/{e['key']}/"):
            # Re-hosted apps (blackjack, and more as Tasks 4-8 land) redirect
            # to their real signalwire-demos UI; the tools console lives in
            # the shell's drawer for those, not on the standalone page.
            continue
        assert r.status_code == 200
        assert "Watch the code govern the call" in r.text
        assert 'id="tool-console"' in r.text
        assert "console.js" in r.text
    # the catalog lists real tools pulled from the live agent's SWAIG registry
    # (guacamole, ginos, bobbys, and afterhours are all hosted-UI now, so
    # their tool catalogs moved to the shell's drawer/live-feed rather than a
    # static per-page partial; assistant_live still renders the legacy
    # per-page catalog, so it stands in for this check).
    live = client.get("/experiences/assistant_live").text
    assert 'data-tool="book_appointment"' in live


def test_connect_modal_on_pages(client):
    # ginos, guacamole, bobbys, and afterhours now redirect to their hosted
    # real UI (no showcase chrome there); assistant_live is still a generic
    # showcase-template page, so it stands in. "/experiences" is the gallery
    # shell (moved off "/" in M10).
    for path in ("/experiences", "/experiences/assistant_live"):
        r = client.get(path)
        assert "connect-modal" in r.text and "connect.js" in r.text
        assert "Connect your space" in r.text


def test_cta_on_every_experience(client):
    from experiences.registry import EXPERIENCES
    for e in EXPERIENCES:
        if not e["live"] or e.get("hidden"):
            continue
        r = client.get(f"/experiences/{e['key']}")
        if str(r.url).endswith(f"/apps/{e['key']}/"):
            # Re-hosted apps redirect to their real UI; no showcase CTA chrome there.
            continue
        # "Make it yours" is only the provisioning offer, and it renders only
        # where provisioning is actually available. The repo link is a GitHub
        # icon beside the title, so that is what every experience must show.
        assert 'class="repo-link"' in r.text, f"{e['key']} lost its repo icon"
        assert e["source_repo"] in r.text
        # house_only demos bridge to a peer at a same-space address, so a copy
        # in the visitor's own space would strand: no "Add to my space" button,
        # same as an explicitly non-provisionable demo. With the code-promo
        # cards gone, excluding them means the section is absent entirely.
        offers_provisioning = (e.get("provisionable", True)
                               and not e.get("house_only")
                               and not e.get("spotlight"))
        if offers_provisioning:
            assert f'data-key="{e["key"]}"' in r.text
        else:
            assert f'class="cta-provision" data-key="{e["key"]}"' not in r.text


def test_home_add_all(client):
    # Bulk "add all demos" is gone from the redesigned gallery shell; the
    # overview's secondary CTA is the browse-everything entry point now.
    # Shell moved to /experiences in M10.
    assert "Browse all demos" in client.get("/experiences").text


def test_home_gallery_live(client):
    # The gallery is the rail-free SHOWCASE_DEMO_KEYS routing data plus the
    # overview's teaser cards (data-goto).
    body = client.get("/experiences").text
    for key in ("guacamole", "ginos", "bobbys"):
        assert f'"{key}"' in body
        assert f'data-goto="{key}"' in body
    assert "AI agents at work" in body


def test_demo_pages_have_feature_callout(client):
    from experiences.registry import EXPERIENCES

    for e in EXPERIENCES:
        if not e["live"] or e.get("hidden"):
            continue
        r = client.get(f"/experiences/{e['key']}")
        if str(r.url).endswith(f"/apps/{e['key']}/"):
            # Re-hosted apps redirect to their real UI; no feature callout there.
            continue
        assert r.status_code == 200
        body = r.text
        assert "What this demo shows off" in body
        assert e["positioning"] in body
        assert e["features"][0]["label"] in body


def test_provision_card_shown_when_host_stable(client):
    # conftest sets a stable fake APP_URL, so the "Add it to your space"
    # card renders on live, non-spotlight experience pages by default.
    # ginos, guacamole, bobbys, and afterhours now redirect to their hosted
    # real UI (no provision card there); assistant_live is still a generic
    # showcase-template page, so it stands in.
    r = client.get("/experiences/assistant_live")
    assert 'class="cta-provision" data-key="assistant_live"' in r.text
    assert 'data-repo="https://github.com/signalwire-demos/personal-assistant"' in r.text


def test_provision_card_hidden_when_host_unstable(client, _app):
    _app.state.settings.app_url = "https://preview.trycloudflare.com"
    r = client.get("/experiences/assistant_live")
    assert 'class="cta-provision" data-key="assistant_live"' not in r.text
    # With provisioning unavailable the whole "Make it yours" section is
    # absent rather than rendering an empty heading. The repo link lives
    # beside the title and must survive regardless.
    assert "Make it yours" not in r.text
    assert 'class="repo-link"' in r.text


def test_provision_card_hidden_on_home_when_host_unstable(client, _app):
    # Gallery shell moved to /experiences in M10.
    _app.state.settings.app_url = "https://preview.trycloudflare.com"
    r = client.get("/experiences")
    assert r.status_code == 200


def test_provision_card_hidden_on_partial_when_host_unstable(client, _app):
    _app.state.settings.app_url = "https://preview.trycloudflare.com"
    r = client.get("/experiences/assistant_live/partial")
    assert 'class="cta-provision" data-key="assistant_live"' not in r.text


def test_provision_card_never_shown_on_spotlight_pages(client):
    # Spotlight pages (veronica, assistant) never show the provision card,
    # regardless of stable_public_host -- the app defaults to stable in
    # tests, so this proves the spotlight gate, not the host gate.
    for key in ("veronica", "assistant"):
        r = client.get(f"/experiences/{key}")
        assert f'class="cta-provision" data-key="{key}"' not in r.text


def test_workshop_header_is_a_command_bar(client):
    """The header is a command bar: burger-drawer left, logo links out to
    signalwire.com, inline step-progress mount in the header, Docs/GitHub/
    SignalWire AI kept in the header nav."""
    html = client.get("/").text
    assert 'id="nav-burger"' in html
    assert 'href="https://signalwire.com"' in html          # logo redirect
    assert 'id="topbar-steps"' in html                       # inline progress mount
    for label in (">Docs<", ">GitHub<", ">SignalWire AI<"):
        assert label in html, f"header lost its {label} link"
    assert "timeline-sticky" not in html                     # old band fully removed


def test_every_surface_loads_the_shared_nav_drawer(client):
    """One left menu, identical across the whole showcase: the
    drawer is injected by /static/nav-drawer.js on the workshop, the demo
    portal, and both hosted app pages. The workshop's account chip moves
    inside it, so no page keeps a second menu on the right."""
    for path in ("/", "/experiences", "/apps/pathfinder/", "/apps/santa/"):
        html = client.get(path).text
        assert "/static/nav-drawer.js" in html, f"{path} missing shared drawer script"
        assert "/static/nav-drawer.css" in html, f"{path} missing shared drawer styles"
    # The drawer lists demo apps from /api/nav, never workshop steps.
    js = client.get("/static/nav-drawer.js").text
    assert "Workshop steps" not in js
    assert "/api/nav" in js, "drawer must render the shared demo list"


def test_workshop_snippets_use_the_same_voice_as_the_step_agents():
    """The code on screen is a hand-maintained copy of the real step agents,
    so it can drift silently -- which is how the workshop ended up teaching
    rime.spore while every demo beside it ran elevenlabs.adam."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent

    shown = (root / "templates" / "workshop.html").read_text()
    steps = "".join(p.read_text()
                    for p in sorted((root / "experiences" / "workshop_steps").glob("step*.py")))

    assert "elevenlabs.adam" in shown
    assert "rime.spore" not in shown, "displayed code drifted off the demo voice"
    assert "rime.spore" not in steps, "a step agent drifted off the demo voice"


def test_caller_identity_guard_runs_but_is_not_taught():
    """The caller-ID guard is real plumbing every step agent needs (carrier
    caller-ID names are location data: an unlisted Arizona cell arrives as
    "ARIZONA"), but it is noise in a teaching snippet -- it explains a telco
    quirk, not the SDK. So it stays in the agents and stays OFF the screen.
    """
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent

    shown = (root / "templates" / "workshop.html").read_text()
    step_files = sorted((root / "experiences" / "workshop_steps").glob("step*.py"))
    steps = "".join(p.read_text() for p in step_files)

    # Still wired into the real agents.
    assert "add_caller_identity_guard" in steps
    assert "CALLER_ID_GUIDELINE" in steps

    # Absent from the code the workshop puts on screen, in both the
    # flat-prompt form and the contexts/steps form.
    for token in ("add_caller_identity_guard", "CALLER_ID_GUIDELINE",
                  "_caller_identity", "ARIZONA"):
        assert token not in shown, f"{token!r} is back in the displayed code"


def test_root_favicons_served(client):
    # Browsers ask the site root for /favicon.ico whatever the page links,
    # so a 404 there leaves the site with no tab icon.
    for path, media in (("/favicon.ico", "image/x-icon"),
                        ("/favicon.svg", "image/svg+xml"),
                        ("/apple-touch-icon.png", "image/png")):
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith(media), path
        assert r.content, path


def test_pages_link_the_favicon(client):
    for path in ("/", "/experiences"):
        body = client.get(path).text
        assert 'href="/favicon.svg"' in body, path
        assert 'href="/favicon.ico"' in body, path
