"""Holy Guacamole's voice picker must actually change the voice.

Saving the choice to localStorage alone sends nothing, so every call would
speak as elevenlabs.adam. The UI sends userVariables.voice and the agent
applies it per call.
"""
import json
import pathlib

APP_JS = (pathlib.Path(__file__).resolve().parent.parent
          / "web" / "apps" / "guacamole" / "app.js").read_text()


def _swml(client, voice=None):
    agent = client.app.state.agents["guacamole"]
    body = {"call": {"call_id": "guac-voice"}}
    if voice is not None:
        body["vars"] = {"userVariables": {"voice": voice, "extension": "holy_guacamole"}}
    r = client.post(agent.route, json=body, auth=agent.get_basic_auth_credentials())
    assert r.status_code == 200, r.text
    return json.loads(r.text) if isinstance(r.text, str) else r.json()


def _languages(doc):
    for section in doc["sections"]["main"]:
        if "ai" in section:
            return section["ai"]["languages"]
    raise AssertionError("no ai verb in SWML")


def test_picked_inworld_voice_is_spoken(client):
    langs = _languages(_swml(client, "inworld.Alex:inworld-tts-1.5-max"))
    assert len(langs) == 1
    blob = json.dumps(langs[0])
    assert "Alex" in blob and "inworld" in blob
    assert "adam" not in blob


def test_picked_elevenlabs_voice_is_spoken(client):
    blob = json.dumps(_languages(_swml(client, "elevenlabs.alice")))
    assert "alice" in blob and "adam" not in blob


def test_unknown_voice_falls_back_to_default(client):
    blob = json.dumps(_languages(_swml(client, "evil.voice\"; drop")))
    assert "adam" in blob and "evil" not in blob


def test_choice_does_not_leak_into_the_next_call(client):
    _swml(client, "elevenlabs.alice")
    blob = json.dumps(_languages(_swml(client)))
    assert "adam" in blob and "alice" not in blob


def test_ui_sends_the_voice_on_the_dial():
    assert "voice: guacamoleSettings.voiceSelection" in APP_JS
    assert "voiceParam" not in APP_JS
