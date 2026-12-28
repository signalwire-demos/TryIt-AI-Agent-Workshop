import re
from pathlib import Path
from fastapi.testclient import TestClient
import app as appmod

ROOT = Path(appmod.__file__).parent / "web" / "apps" / "healthcare"


def _client():
    return TestClient(appmod.create_server().app)


def test_page_served():
    r = _client().get("/apps/healthcare/")
    assert r.status_code == 200
    assert "Chat with Ava" in r.text


def test_page_includes_bridge_and_bundle():
    html = (ROOT / "index.html").read_text()
    assert "/apps/_bridge.js" in html
    assert "/apps/healthcare/address-widget.umd.js" in html


def test_page_uses_riverside_api_and_lazy_token():
    html = (ROOT / "index.html").read_text()
    for path in ("/api/healthcare/config", "/api/healthcare/code",
                 "/api/healthcare/events", "/api/token/healthcare"):
        assert path in html
    assert "switchToVoice" in html
    # every page patch from the standalone page survives
    for patch in ("_leadMedium", "_openConsentModal", "train: false", "backToChatAt", "MAX_CALL_MS"):
        assert patch in html


def test_page_has_no_root_relative_standalone_routes():
    html = (ROOT / "index.html").read_text()
    assert not re.search(r"fetch\('/(code|config|events)", html)


def test_bundle_served_as_javascript():
    r = _client().get("/apps/healthcare/address-widget.umd.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert r.content == (ROOT / "address-widget.umd.js").read_bytes()


def test_visible_copy_rules():
    html = (ROOT / "index.html").read_text()
    body = html[html.index("<body>"):html.index("<script")]
    assert "—" not in html
    assert not re.search(r"\b(just|simply|easy|easily|straightforward)\b", body, re.I)


def test_old_riverside_address_redirects_to_healthcare(client):
    r = client.get("/apps/riverside/", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/apps/healthcare/"


def test_suggested_replies_live_in_the_chat_window_not_the_header():
    html = (ROOT / "index.html").read_text()
    assert 'form[part="composer"]' in html and "sw-suggest" in html   # injected above the message box
    assert 'class="say"' not in html                                   # no header buttons


def test_page_follows_the_showcase_house_layout():
    html = (ROOT / "index.html").read_text()
    assert "/static/nav-drawer.js" in html and "ShowcaseNav" in html          # the showcase menu, as in Pathfinder
    assert "Code runs every step." in html
    for step in ("intake", "verify", "triage", "upcoming", "reschedule", "care_team", "schedule", "wrap_up"):
        assert f'data-step="{step}"' in html                                    # the step rail mirrors agent.py
    for field in ("r-id", "r-ins", "r-upcoming", "r-appt", "r-care"):         # records written by the tools
        assert f'id="{field}"' in html


def test_triage_question_offers_request_chips():
    html = (ROOT / "index.html").read_text()
    for chip in ("Change my appointment", "When is my upcoming appointment?",
                 "Can I take ibuprofen with my medication?", "Book a visit"):
        assert f'"{chip}"' in html or f"'{chip}'" in html
    assert "Yes, still covered" not in html  # insurance on file is assumed current, never asked about


def test_booking_asks_reason_with_blood_work_and_checkup_chips():
    html = (ROOT / "index.html").read_text()
    assert "const REASONS = ['Blood work', 'Annual checkup'];" in html
    assert "convo.step === 'schedule' && REASON_RE.test(said)) return REASONS" in html


def test_reason_regex_matches_brings():
    html = (ROOT / "index.html").read_text()
    assert "brings? you in" in html


def test_chips_are_large_and_defined():
    html = (ROOT / "index.html").read_text()
    rule = html[html.index(".sw-suggest button {"):]
    rule = rule[:rule.index("}")]
    assert "font-size:15px" in rule and "1.5px solid" in rule


def test_after_resolution_the_suggestions_only_offer_wrap_up_replies():
    html = (ROOT / "index.html").read_text()
    assert "convo.resolved" in html and "convo.booked" not in html
    # "anything else I can help you with" must not fall through to the request chips
    assert html.index("[/anything else/") < html.index("[/what can i help|help you with/")


def test_triage_chips_key_off_the_step_not_the_wording():
    html = (ROOT / "index.html").read_text()
    assert "convo.step === 'triage'" in html
    assert html.index("convo.step === 'triage'") < html.index("SUGGEST.find(")
    assert "route_request" in html and "#40E0D0" in html


def test_page_loads_no_sdk_of_its_own():
    """The page never touches window.SignalWire: the address widget bundles its
    own @signalwire/js and builds its client from widget.token/destination. A
    CDN SDK tag here would be dead weight, so there is none to keep in step."""
    html = (ROOT / "index.html").read_text()
    assert "cdn.signalwire.com" not in html
    assert "window.SignalWire" not in html and "SignalWire.SignalWire" not in html
