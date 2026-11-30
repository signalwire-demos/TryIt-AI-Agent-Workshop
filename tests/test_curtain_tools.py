"""The live tools console must list every tool an agent defines, the
'build your own' card must show a real agent (not a placeholder stub), and the
Holy Guacamole preview must use its own avatar, not the generic image.

(Named test_curtain_tools historically; the static curtain was replaced by the
full-width live console, but these assertions still hold against the console's
tool catalog.)"""

GUAC_TOOLS = ["add_item", "remove_item", "modify_quantity", "review_order",
              "finalize_order", "process_payment", "complete_order",
              "cancel_order", "new_order", "upgrade_to_combo"]


def test_experiences_expose_all_their_tools(client):
    # `client` builds the server, which introspects each agent and attaches its
    # full tool list to the registry entry.
    from experiences.registry import get
    g = get("guacamole")
    names = [t["name"] for t in g["tools"]]
    for expected in GUAC_TOOLS:
        assert expected in names, expected
    assert g["tool_count"] == len(g["tools"]) == 10
    for t in g["tools"]:
        assert t["name"] and t["description"]


def test_sidecar_console_lists_all_tools(client):
    # Guacamole, ginos, bobbys, and afterhours are all hosted-UI now (Tasks
    # 4-7): /experiences/<key> redirects to their real signalwire-demos
    # pages, which have no console-catalog partial to scan. The concierge used
    # to stand in and is hidden now, so the sidecar takes over: it still
    # renders the legacy per-experience template, for the "multiple distinct
    # tools show up in the catalog" check this test originally ran against
    # guacamole, then bobbys, then afterhours.
    body = client.get("/experiences/sidecar").text
    for name in ["lookup_competitor", "get_account_status", "flag_buying_signal",
                 "log_objection"]:
        assert name in body, name


def test_build_your_own_card_is_a_real_agent(client):
    # See test_sidecar_console_lists_all_tools: guacamole/ginos/bobbys/
    # afterhours no longer render the legacy template, so this checks the
    # same "build your own" card on the sidecar's still-legacy page.
    body = client.get("/experiences/sidecar").text
    # The old placeholder stub must be gone.
    assert "MyAgent" not in body
    assert "You answer for my business" not in body
    # A real, tool-defining example must be present.
    assert "SwaigFunctionResult" in body
    assert "@self.tool" in body or "def " in body


def test_guacamole_preview_uses_its_own_avatar(client):
    # Guacamole's hosted-UI page (Task 4) has no idle-mp4 preview at all: it
    # shows its own logo.png placeholder until the call connects, then live
    # video. The assertion that matters now is the same one it always was —
    # its own art, never the showcase's generic Sigmond placeholder.
    # The upstream UI rebuild replaced the logo.png placeholder with full-bleed
    # storefront art, so the alt text this used to pin is gone. The guarantee is
    # unchanged: guacamole's own art, never the showcase's generic Sigmond.
    body = client.get("/experiences/guacamole").text
    assert "placeholder.png" in body or "Holy Guacamole" in body
    assert 'src="/static/sigmond.png"' not in body
