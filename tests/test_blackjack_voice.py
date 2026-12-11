"""Blackjack's dealer-voice picker must change the voice, per call, per visitor.

The UI (web/apps/blackjack/app.js) keeps the pick in localStorage and sends it
as userVariables.voice on the dial. The agent reads it from that call's SWML
request, checks it against the vendor lists the dropdown is built from, and
otherwise deals as elevenlabs.adam. Unlike upstream (a per-guest map, later
SQLite) nothing is stored server-side, so one visitor's pick cannot reach
another's call.
"""
import json
import pathlib

APP_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "apps" / "blackjack"
APP_JS = (APP_DIR / "app.js").read_text()
AGENT_SRC = (pathlib.Path(__file__).resolve().parent.parent
             / "experiences" / "blackjack" / "agent.py").read_text()


def _swml(client, voice=None, call_id="bj-voice"):
    agent = client.app.state.agents["blackjack"]
    body = {"call": {"call_id": call_id}}
    if voice is not None:
        body["vars"] = {"userVariables": {"voice": voice, "interface": "web-ui"}}
    r = client.post(agent.route, json=body, auth=agent.get_basic_auth_credentials())
    assert r.status_code == 200, r.text
    return r.json()


def _languages(doc):
    for section in doc["sections"]["main"]:
        if "ai" in section:
            return section["ai"]["languages"]
    raise AssertionError("no ai verb in SWML")


def test_picked_elevenlabs_voice_is_spoken(client):
    langs = _languages(_swml(client, "elevenlabs.rachel"))
    assert len(langs) == 1
    blob = json.dumps(langs[0])
    assert "rachel" in blob and "adam" not in blob


def test_picked_voice_from_another_vendor_is_spoken(client):
    blob = json.dumps(_languages(_swml(client, "amazon.Danielle:neural:en-US")))
    assert "Danielle" in blob and "amazon" in blob and "adam" not in blob


def test_unknown_voice_falls_back_to_default(client):
    blob = json.dumps(_languages(_swml(client, "evil.voice\"; drop")))
    assert "adam" in blob and "evil" not in blob


def test_speechify_is_not_selectable(client):
    # Upstream gates Speechify off (engine not live); this port ships no list.
    assert not (APP_DIR / "speechify_voices.json").exists()
    blob = json.dumps(_languages(_swml(client, "speechify.beatrice_32")))
    assert "adam" in blob and "speechify" not in blob


def test_missing_voice_falls_back_to_default(client):
    langs = _languages(_swml(client))
    assert len(langs) == 1 and "adam" in json.dumps(langs)


def test_nothing_persists_between_calls(client):
    # One visitor picks a voice; the next call (another visitor, no pick)
    # must not inherit it, and the shared agent's languages stay the default.
    _swml(client, "elevenlabs.rachel", call_id="visitor-a")
    blob = json.dumps(_languages(_swml(client, call_id="visitor-b")))
    assert "adam" in blob and "rachel" not in blob
    agent = client.app.state.agents["blackjack"]
    assert "rachel" not in json.dumps(agent._languages)
    # Interleaved picks stay with their own call.
    a = json.dumps(_languages(_swml(client, "openai.alloy", call_id="visitor-c")))
    b = json.dumps(_languages(_swml(client, "elevenlabs.rachel", call_id="visitor-d")))
    assert "alloy" in a and "rachel" not in a
    assert "rachel" in b and "alloy" not in b


def test_agent_keeps_no_server_side_voice_store():
    src = AGENT_SRC.lower()
    for marker in ("sqlite", "_voice_by_guest", "set_voice_for_guest"):
        assert marker not in src, marker


def test_every_offered_voice_is_allowed():
    from experiences.blackjack.agent import ALLOWED_VOICES, DEFAULT_VOICE
    offered = set()
    for path in APP_DIR.glob("*_voices.json"):
        offered.update(v["voiceId"] for v in json.loads(path.read_text()))
    assert offered and offered <= ALLOWED_VOICES
    assert DEFAULT_VOICE == "elevenlabs.adam" in offered


def test_ui_sends_the_voice_on_the_dial():
    assert "voice: blackjackSettings.voiceSelection || DEFAULT_VOICE_ID" in APP_JS
    assert "const DEFAULT_VOICE_ID = 'elevenlabs.adam'" in APP_JS
    # Every vendor file the UI fetches ships, relative to the app document.
    for name in __import__("re").findall(r"file: '([^']+)'", APP_JS):
        assert not name.startswith("/"), name
        assert (APP_DIR / name).is_file(), name
    # Kept in the visitor's browser, not sent anywhere but the dial.
    assert "localStorage.setItem('blackjackSettings'" in APP_JS
    assert "?voice=" not in APP_JS
