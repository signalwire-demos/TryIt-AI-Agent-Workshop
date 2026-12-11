"""AfterHours' voice picker is per caller, never shared between visitors.

Upstream (b25612f/918b24d) wrote the pick to one /tmp file through
/get_token?voice=, so any visitor changed the voice for every caller. Here the
UI keeps the pick in localStorage and sends it as userVariables.voice on the
dial, and the agent applies it to that one SWML render only.
"""
import json
import pathlib

from experiences.afterhours import agent as ah

_APP = pathlib.Path(__file__).resolve().parent.parent / "web" / "apps" / "afterhours"
APP_JS = (_APP / "app.js").read_text()
AGENT_PY = pathlib.Path(ah.__file__).read_text()


def _swml(client, voice=None, call_id="ah-voice"):
    agent = client.app.state.agents["afterhours"]
    body = {"call": {"call_id": call_id}}
    if voice is not None:
        body["vars"] = {"userVariables": {"voice": voice, "interface": "web-ui"}}
    r = client.post(agent.route, json=body, auth=agent.get_basic_auth_credentials())
    assert r.status_code == 200, r.text
    return r.json()


def _ai(doc):
    for section in doc["sections"]["main"]:
        if "ai" in section:
            return section["ai"]
    raise AssertionError("no ai verb in SWML")


def _voice_blob(doc):
    return json.dumps(_ai(doc)["languages"])


def test_allowlist_is_the_dropdown_lists():
    ids = set()
    for name in ("inworld_voices.json", "elevenlabs_voices.json"):
        ids |= {v["voiceId"] for v in json.loads((_APP / name).read_text())}
    assert ah.ALLOWED_VOICES == ids
    assert ah.DEFAULT_VOICE == "elevenlabs.adam" and ah.DEFAULT_VOICE in ids


def test_picked_inworld_voice_is_spoken(client):
    langs = _ai(_swml(client, "inworld.Alex:inworld-tts-1.5-max"))["languages"]
    assert len(langs) == 1
    blob = json.dumps(langs[0])
    assert "Alex" in blob and "inworld" in blob and "adam" not in blob


def test_picked_elevenlabs_voice_is_spoken(client):
    blob = _voice_blob(_swml(client, "elevenlabs.alice"))
    assert "alice" in blob and "adam" not in blob


def test_missing_voice_is_the_default(client):
    blob = _voice_blob(_swml(client))
    assert "adam" in blob


def test_unknown_or_malformed_voice_falls_back(client):
    for bad in ("evil.voice\"; drop", "elevenlabs.nobody", "", ["elevenlabs.alice"],
                {"id": "elevenlabs.alice"}, 7):
        blob = _voice_blob(_swml(client, bad))
        assert "adam" in blob and "evil" not in blob and "alice" not in blob, bad


def test_nothing_is_stored_between_calls(client):
    agent = client.app.state.agents["afterhours"]
    before = json.dumps(agent._languages, sort_keys=True, default=str)
    _swml(client, "elevenlabs.alice", call_id="ah-a")
    # The shared instance is untouched, and the next caller -- who picked
    # nothing -- gets the default, not the previous caller's voice.
    assert json.dumps(agent._languages, sort_keys=True, default=str) == before
    blob = _voice_blob(_swml(client, call_id="ah-b"))
    assert "adam" in blob and "alice" not in blob
    # Two different picks back to back each get their own.
    assert "Alex" in _voice_blob(_swml(client, "inworld.Alex:inworld-tts-1.5-max", "ah-c"))
    assert "alice" in _voice_blob(_swml(client, "elevenlabs.alice", "ah-d"))


def test_per_call_render_keeps_the_rest_of_the_swml(client):
    """The dynamic-config copy must not drop the avatar media or contexts."""
    ai = _ai(_swml(client, "elevenlabs.alice"))
    assert ai["params"]["video_idle_file"].endswith("afterhours/sigmond_pc_idle.mp4")
    assert ai["params"]["video_talking_file"].endswith("afterhours/sigmond_pc_talking.mp4")
    assert "contexts" in json.dumps(ai["prompt"])


def test_no_server_side_voice_store():
    # Upstream's mechanism must not come back: no token query, no temp file.
    for src in (APP_JS, AGENT_PY):
        assert "/get_token" not in src
        assert "/tmp" not in src
        assert "voice=" not in src.replace("voice=DEFAULT_VOICE", "").replace("voice=voice", "")


def test_ui_sends_the_voice_on_the_dial_and_keeps_it_in_localstorage():
    assert "voice: afterhoursSettings.voiceSelection" in APP_JS
    assert "localStorage.setItem('afterhoursSettings'" in APP_JS
    assert "DEFAULT_VOICE_ID = 'elevenlabs.adam'" in APP_JS
    # Relative paths: the app is mounted at /apps/afterhours/.
    assert "'/inworld_voices.json'" not in APP_JS and "'/elevenlabs_voices.json'" not in APP_JS
