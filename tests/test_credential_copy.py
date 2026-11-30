"""Copy/UX fixes for credential entry (issue #679, Adam Kalsey 2026-09-16).

Project API tokens moved from `PT` + 50 hex chars to `swapi_` + 42
alphanumeric chars; both formats keep working forever, and tokens must stay
opaque strings (no pattern, no length assumption, anywhere). These tests
only check copy: placeholders, hint text, and the rejection message. They
never encode a token shape check themselves.

Covers three surfaces:
- Portal "Connect your space" dialog (templates/_connect.html, rendered via
  shell.html on GET /experiences).
- Workshop connect drawer (templates/workshop.html, #cd-project/#cd-token,
  rendered via GET /).
- Workshop wizard step (templates/workshop.html, #wiz-project/#wiz-token --
  built from a JS template string, so it appears in the raw response body
  even though it is never executed by the test client).
"""
import pytest

from swx import creds


UUID_PLACEHOLDER = "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
TOKEN_PLACEHOLDER = 'placeholder="swapi_…"'


def test_home_has_no_stale_token_or_project_placeholders(client):
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.text
    assert 'placeholder="PT' not in body
    assert 'placeholder="PX' not in body


def test_experiences_has_no_stale_token_or_project_placeholders(client):
    resp = client.get("/experiences")
    assert resp.status_code == 200
    body = resp.text
    assert 'placeholder="PT' not in body
    assert 'placeholder="PX' not in body


def test_workshop_drawer_token_field(client):
    body = client.get("/").text
    assert 'id="cd-token"' in body
    assert TOKEN_PLACEHOLDER in body
    assert 'id="cd-project"' in body
    assert UUID_PLACEHOLDER in body


def test_workshop_wizard_token_field(client):
    body = client.get("/").text
    # Wizard markup lives inside a JS template string; still present as raw text.
    assert 'id="wiz-token"' in body
    assert 'id="wiz-project"' in body
    assert TOKEN_PLACEHOLDER in body
    assert UUID_PLACEHOLDER in body


def test_portal_dialog_token_field(client):
    body = client.get("/experiences").text
    assert 'id="connect-token"' in body
    assert TOKEN_PLACEHOLDER in body


# ---- paste-first rebuild: the lines the owner cut, and what replaced them ----
#
# The token-shape hint ("New tokens start with swapi_...") encouraged exactly
# the pattern-matching issue #679 forbids, and the drawer's second reassurance
# line repeated the sub above it. Both are gone from every surface, along with
# the aria-describedby hooks that pointed at them.

REMOVED_LINES = (
    "New tokens start with swapi_. Older PT tokens work too.",
    "Stays on the server, scoped to your session, never shared with other attendees.",
)
REMOVED_HINT_IDS = ('"cd-token-hint"', '"wiz-token-hint"', '"connect-token-hint"')


@pytest.mark.parametrize("path", ["/", "/experiences"])
def test_removed_credential_lines_are_gone(client, path):
    body = client.get(path).text
    for line in REMOVED_LINES:
        assert line not in body, line
    assert "older pt tokens work too" not in body.lower()
    for hint_id in REMOVED_HINT_IDS:
        assert hint_id not in body, hint_id


@pytest.mark.parametrize("path", ["/", "/experiences"])
def test_paste_panel_is_no_longer_a_collapsed_details(client, path):
    """The paste path is the primary route now, so it is always open: no
    <details>/<summary> wrapper anywhere."""
    body = client.get(path).text
    assert '<details class="cred-paste"' not in body
    assert 'class="cred-paste"' in body


def test_recommended_tag_on_all_three_surfaces(client):
    """Drawer + wizard on /, portal dialog on /experiences."""
    home = client.get("/").text
    experiences = client.get("/experiences").text
    assert home.count(">Recommended<") == 2, home.count(">Recommended<")
    assert experiences.count(">Recommended<") == 1
    assert home.count('class="cred-paste-tag"') == 2
    assert experiences.count('class="cred-paste-tag"') == 1


def test_or_rule_on_all_three_surfaces(client):
    home = client.get("/").text
    experiences = client.get("/experiences").text
    assert home.count('class="cred-or"') == 2, home.count('class="cred-or"')
    assert experiences.count('class="cred-or"') == 1
    assert home.count(">OR<") == 2
    assert experiences.count(">OR<") == 1


def test_paste_panel_heading_and_hint_on_all_three_surfaces(client):
    home = client.get("/").text
    experiences = client.get("/experiences").text
    heading = "Paste your .env from the Dashboard"
    hint = ("Copy the .ENV block from the API Token Created dialog, or drop "
            "the .env file here.")
    assert home.count(heading) == 2
    assert experiences.count(heading) == 1
    assert home.count(hint) == 2
    assert experiences.count(hint) == 1


def test_wizard_doc_link_url_unchanged(client):
    body = client.get("/").text
    assert "Where's my API token?" in body
    assert "/apis/authorization" in body


def test_wizard_and_portal_have_cannot_see_token_line(client):
    home_body = client.get("/").text
    experiences_body = client.get("/experiences").text
    line = "Cannot see your token? Create a new one in the Dashboard's API pane."
    assert line in home_body
    assert line in experiences_body


def test_validate_rejection_message_explains_token_reissue(monkeypatch):
    class R401:
        status_code = 401

        def raise_for_status(self):
            pass

    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: R401())
    with pytest.raises(ValueError) as excinfo:
        creds.validate({"space": "x.signalwire.com", "project_id": "p", "token": "t"})
    message = str(excinfo.value)
    # The old bare message is gone -- the sentence must not stand alone.
    assert message != "SignalWire rejected these credentials."
    assert "SignalWire rejected these credentials." in message
    assert "Tokens cannot be viewed again after creation" in message
    assert "create a new API token in the Dashboard" in message
    assert "—" not in message  # no em-dash
