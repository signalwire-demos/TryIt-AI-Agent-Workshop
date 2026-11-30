"""Complete Sigmond is three agents, one per channel.

One agent served all three call paths -- inbound PSTN, the browser video call,
and the outbound "Sigmond calls you" -- from a single parameter set, and the
three channels want genuinely different things:

  * The browser call wants a video avatar and vision. A phone call cannot use
    either, and worse, `enable_vision` opens a `vision` step in the
    contexts/steps machine that is reachable from every topic -- so a PSTN
    caller with no camera could be walked into "let me look at you".
  * The outbound call is the only one where the far end speaks first. The
    person who just picked up says "hello?", and an agent that talks over that
    is the classic robocall tell.
  * Recording format is the reason the avatar was black. AgentBase defaults
    record_format to "mp4" (a video container); the complete agent overrode it
    to "wav", which is audio-only. Seven other agents in this repo render an
    avatar and none of them record at all, so none of them hit it.

To the visitor all three are "Version 4 - Complete Sigmond": same persona,
voice, topics and tools. Only the channel plumbing differs, which is what these
tests pin.

Parameter values and their allowed ranges come from the SWML ai.params
reference (outbound_attention_timeout default 120000, range 10,000-600,000;
attention_timeout accepts 0 or 10,000-600,000; wait_for_user = "wait for the
user to speak first").
"""
import json

import pytest


def _swml(cls, tmp_path):
    import db as dbmod
    dbmod.init_db(f"sqlite:///{tmp_path}/t.db")
    return json.loads(cls(route="/x")._render_swml())


def _ai(swml):
    for verb in swml["sections"]["main"]:
        if "ai" in verb:
            return verb["ai"]
    raise AssertionError("no `ai` verb")


def _params(swml):
    return _ai(swml).get("params") or {}


def _verbs(swml):
    return [k for verb in swml["sections"]["main"] for k in verb]


def _step_names(swml):
    ctx = _ai(swml)["prompt"]["contexts"]["default"]["steps"]
    return [s["name"] for s in ctx]


@pytest.fixture()
def audio(tmp_path):
    from experiences.workshop_steps.step11_complete import CompleteAgent
    return _swml(CompleteAgent, tmp_path)


@pytest.fixture()
def video(tmp_path):
    from experiences.workshop_steps.step11_complete import CompleteVideoAgent
    return _swml(CompleteVideoAgent, tmp_path)


@pytest.fixture()
def outbound(tmp_path):
    from experiences.workshop_steps.step11_complete import CompleteOutboundAgent
    return _swml(CompleteOutboundAgent, tmp_path)


# -- the recording format that made the avatar black ---------------------

def test_the_video_route_records_in_a_video_container(video):
    """THE video fix. AgentBase defaults record_format to mp4 for a reason; the
    complete agent forced wav, which is audio-only, and the avatar had nowhere
    to render."""
    rec = next(v["record_call"] for v in video["sections"]["main"] if "record_call" in v)
    assert rec["format"] == "mp4", "a wav recording pins the leg to audio"


def test_the_audio_routes_still_record_as_wav(audio, outbound):
    """A phone call has no video to capture, and wav keeps the file small."""
    for swml in (audio, outbound):
        rec = next(v["record_call"] for v in swml["sections"]["main"] if "record_call" in v)
        assert rec["format"] == "wav"


def test_every_route_still_records(audio, video, outbound):
    """record_call is what returns record_call_url in SWMLVars, which powers the
    admin Recording tab. Fixing video must not cost that."""
    for swml in (audio, video, outbound):
        assert "record_call" in _verbs(swml)


def test_recording_starts_before_the_ai_verb(video):
    v = _verbs(video)
    assert v.index("record_call") < v.index("ai")


# -- vision belongs to the video channel only ---------------------------

def test_only_the_video_route_enables_vision(audio, video, outbound):
    assert _params(video).get("enable_vision") is True
    for swml in (audio, outbound):
        assert "enable_vision" not in _params(swml)


def test_only_the_video_route_carries_avatar_files(audio, video, outbound):
    p = _params(video)
    for key in ("video_idle_file", "video_talking_file"):
        assert p.get(key), f"video route missing {key}"
    for swml in (audio, outbound):
        assert not [k for k in _params(swml) if k.startswith("video_")]


def test_the_video_route_has_a_listening_state(video):
    """Documented and previously unused: with only idle and talking, the avatar
    looks idle while the caller is speaking."""
    assert _params(video).get("video_listening_file")


def test_the_vision_step_exists_only_where_a_camera_can(audio, video, outbound):
    """The real defect behind enable_vision on audio: `vision` is a step in the
    state machine reachable from every topic, so a phone caller could be walked
    into it."""
    assert "vision" in _step_names(video)
    for swml in (audio, outbound):
        assert "vision" not in _step_names(swml)


def test_no_step_offers_vision_as_a_transition_on_audio(audio, outbound):
    """Removing the step is not enough -- every other step lists its valid
    transitions, and a dangling `vision` target would be an invalid step."""
    for swml in (audio, outbound):
        for step in _ai(swml)["prompt"]["contexts"]["default"]["steps"]:
            assert "vision" not in (step.get("valid_steps") or [])


def test_audio_routes_do_not_expose_the_vision_tool(audio, outbound):
    for swml in (audio, outbound):
        for step in _ai(swml)["prompt"]["contexts"]["default"]["steps"]:
            fns = step.get("functions")
            if isinstance(fns, list):
                assert "get_visual_input" not in fns


# -- the outbound channel is the one where they speak first -------------

def test_outbound_waits_for_the_person_who_answered(outbound):
    """They say "hello?" first. Talking over that is the robocall tell."""
    assert _params(outbound).get("wait_for_user") is True


def test_inbound_and_video_greet_first(audio, video):
    """The caller dialled us and is waiting to be greeted."""
    for swml in (audio, video):
        assert _params(swml).get("wait_for_user") is not True


def test_outbound_gives_the_recipient_longer_to_respond(outbound):
    """outbound_attention_timeout exists precisely because someone who just
    answered needs longer than someone who dialled in."""
    t = _params(outbound).get("outbound_attention_timeout")
    assert t, "outbound route has no outbound_attention_timeout"
    assert 10_000 <= t <= 600_000, f"{t} is outside the documented range"


def test_every_timeout_is_inside_its_documented_range(audio, video, outbound):
    """attention_timeout accepts 0 or 10,000-600,000. A "helpful" 5000 would be
    silently invalid, so pin the bounds rather than the value."""
    for swml in (audio, video, outbound):
        at = _params(swml).get("attention_timeout")
        if at is not None:
            assert at == 0 or 10_000 <= at <= 600_000, f"attention_timeout {at} invalid"


# -- to the visitor, all three are the same agent -----------------------

def test_all_three_share_persona_voice_and_topics(audio, video, outbound):
    def voice(s):
        return [l["voice"] for l in _ai(s).get("languages", [])]

    assert voice(audio) == voice(video) == voice(outbound)
    for swml in (audio, video, outbound):
        prompt = json.dumps(_ai(swml)["prompt"])
        assert "Sigmond" in prompt
    # Same topic set apart from vision, which only a camera can serve.
    shared = {"greeting", "weather", "joke", "time", "math", "wrap_up"}
    for swml in (audio, video, outbound):
        assert shared.issubset(set(_step_names(swml)))


def test_all_three_keep_the_server_side_call_cap(audio, video, outbound):
    for swml in (audio, video, outbound):
        assert "300" in json.dumps(swml)


def test_the_channel_variants_are_not_workshop_steps():
    """WORKSHOP_AGENTS drives VALID_ROUTES and the step UI. Adding channel
    variants there would make them selectable versions in the workshop."""
    from experiences.workshop_steps import WORKSHOP_AGENTS, WORKSHOP_CHANNEL_AGENTS
    step_slugs = {slug for slug, _ in WORKSHOP_AGENTS}
    assert step_slugs == {"hello", "tool", "skills", "complete"}
    variant_slugs = {slug for slug, _ in WORKSHOP_CHANNEL_AGENTS}
    assert variant_slugs.isdisjoint(step_slugs)


# -- each call path reaches its own agent --------------------------------

def test_the_browser_dials_the_video_variant():
    """/api/relay/config mints the token for the in-browser call, the only
    channel that can carry video."""
    src = (__import__("pathlib").Path("routes/workshop_api.py")).read_text()
    assert 'slug = "complete-video"' in src


def test_the_outbound_capstone_dials_the_outbound_variant():
    src = (__import__("pathlib").Path("routes/workshop_api.py")).read_text()
    assert "_OUTBOUND_AGENT_ROUTE" in src
    assert '_OUTBOUND_AGENT_ROUTE = "/agents/workshop/complete-outbound"' in src


def test_inbound_lines_still_reach_the_audio_agent():
    """workshop_lines routes one PSTN number per STEP; those must keep hitting
    the audio agent, not a channel variant."""
    from workshop_lines import SLUGS
    assert SLUGS == ("hello", "tool", "skills", "complete")


def test_video_preference_follows_the_video_slug():
    """The trap: prefer_video matched the literal "complete", so pointing the
    browser at "complete-video" would silently stop preferring video and hand
    it ?channel=audio again -- re-creating the black avatar."""
    src = (__import__("pathlib").Path("swx/provision.py")).read_text()
    assert 'prefer_video = slug.endswith("-video")' in src
    assert 'prefer_video = slug == "complete"' not in src


def test_all_three_variants_are_mounted():
    src = (__import__("pathlib").Path("app.py")).read_text()
    assert "WORKSHOP_CHANNEL_AGENTS" in src
    assert "list(WORKSHOP_AGENTS) + list(WORKSHOP_CHANNEL_AGENTS)" in src
