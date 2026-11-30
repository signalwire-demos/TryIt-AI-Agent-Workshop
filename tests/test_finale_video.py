"""The finale is a VIDEO call: Sigmond has a face, the caller sees themselves,
and Sigmond can actually look.

Three things have to line up, and each one fails silently on its own:

  1. `enable_vision` + the avatar clips must reach `ai.params`. They are
     schema fields on AIParams, so set_params() is the right home; putting
     them anywhere else is accepted and ignored.
  2. A STEP must expose `get_visual_input`. This prompt is a contexts/steps
     state machine and every step scopes its own functions, so an internal
     function that no step lists is one the model may never call. Turning
     vision on at the platform level is necessary and not sufficient — this
     is the gap that made "hey Sigmond, what do you see?" go nowhere.
  3. The browser has to send a camera and show it back. Without a self-view
     the caller cannot tell a covered lens from an agent that cannot see,
     and "I can't see anything" looks like a broken demo instead of a
     closed shutter.
"""
import json
import pathlib

import pytest

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
_WIDGET = (WEB / "call-widget.js").read_text()
_WORKSHOP_HTML = (pathlib.Path(__file__).resolve().parent.parent
                  / "templates" / "workshop.html").read_text()


@pytest.fixture(scope="module")
def ai():
    # The finale's VIDEO channel is its own agent now. Complete Sigmond is
    # three agents -- inbound PSTN, browser video, outbound -- and everything
    # this file asserts (enable_vision, the avatar clips, the vision step) is
    # true of the video one by design and deliberately absent from the phone
    # ones: on an audio call `vision` was a step every topic could transition
    # into for a caller with no camera.
    from experiences.workshop_steps.step11_complete import CompleteVideoAgent
    doc = json.loads(CompleteVideoAgent()._render_swml())
    return [s["ai"] for s in doc["sections"]["main"]
            if isinstance(s, dict) and "ai" in s][0]


@pytest.fixture(scope="module")
def steps(ai):
    return {s["name"]: s for s in ai["prompt"]["contexts"]["default"]["steps"]}


# --- 1. the platform-level switches ---------------------------------------

def test_vision_is_enabled_in_ai_params(ai):
    assert ai["params"]["enable_vision"] is True, (
        "without this the platform never offers get_visual_input at all")


def test_sigmond_has_an_avatar(ai):
    """Sigmond renders as a video avatar on a video-capable channel. The
    platform switches between these clips by agent state; with neither set he
    is a black rectangle."""
    params = ai["params"]
    assert params.get("video_idle_file"), "no idle clip: no face between turns"
    assert params.get("video_talking_file"), "no talking clip: no face while speaking"
    for key in ("video_idle_file", "video_talking_file"):
        assert params[key].startswith("https://"), (
            f"{key} must be a fetchable https URL, not {params[key]!r}")


# --- 2. a step has to actually expose the function -------------------------

def test_a_vision_step_exists_and_owns_get_visual_input(steps):
    assert "vision" in steps, (
        "enable_vision alone is not enough in a contexts/steps prompt")
    assert steps["vision"]["functions"] == ["get_visual_input"]


def test_every_topic_can_reach_vision(steps):
    """The caller asks "what do you see?" whenever they think of it, not only
    from a menu. Any topic step that cannot reach vision is a dead end for the
    question."""
    unreachable = [name for name, s in steps.items()
                   if name not in ("vision", "wrap_up")
                   and "vision" not in (s.get("valid_steps") or [])]
    assert not unreachable, f"cannot reach vision from: {unreachable}"


def test_vision_leads_back_out(steps):
    """A step the caller cannot leave strands the call on one topic."""
    assert steps["vision"].get("valid_steps"), "vision is a one-way trip"
    assert "wrap_up" in steps["vision"]["valid_steps"]


def test_vision_step_forbids_inventing_a_scene(steps):
    """A vision model that answers from imagination is worse than one that
    admits the camera is off, because it is convincing."""
    body = json.dumps(steps["vision"]).lower()
    assert "never invent" in body or "do not invent" in body


def test_the_agent_is_told_it_can_see(ai):
    """The model will not route to a step it does not know it has."""
    prompt = json.dumps(ai["prompt"]).lower()
    assert "see" in prompt and "camera" in prompt


# --- 2b. the one function step scoping cannot contain -----------------------

def test_greeting_still_scopes_no_functions(steps):
    """The premise of the guard below. If this ever changes, the guard's
    reasoning needs rechecking rather than silently becoming decoration."""
    assert steps["greeting"].get("functions") in ("none", [], None)


def test_the_camera_is_fenced_off_from_non_visual_questions(ai):
    """A real call: the caller asked for the date while in `greeting`.

    `greeting` scopes functions="none", but enable_vision turns
    get_visual_input on at the PLATFORM level, so it stays callable from every
    step regardless. It was the only tool the model could reach, so it asked
    the camera what the date was and the vision model answered "I'm unable to
    provide the current date and time" -- 1 tool call, 0 transitions, and a
    caller who never got their answer.

    Step scoping cannot fix this one, so the constraint has to be a prompt
    section the model carries into every step.
    """
    pom = {s.get("title"): json.dumps(s).lower()
           for s in ai["prompt"]["contexts"]["default"]["pom"]}
    assert "Camera Limits" in pom, (
        "the guard has to be a global section: a step-scoped instruction is "
        "invisible from the step the model actually misused it in. Sections: "
        + repr(list(pom)))
    body = pom["Camera Limits"]
    # It must name the tool. "your eyes" is prose the model cannot map onto a
    # tool call it is deciding whether to make.
    assert "get_visual_input" in body
    # ...and name the topics it must not be used to answer, because "only use
    # it for visual questions" left the model to classify "what is the date"
    # as visual once already.
    for topic in ("date", "time", "weather", "calculat"):
        assert topic in body, topic
    # ...and say where those answers actually live.
    assert "step" in body or "topic" in body


def test_the_audio_agents_do_not_carry_the_camera_guard():
    """No enable_vision means no get_visual_input to misuse, and prompt budget
    spent on a tool that does not exist is prompt budget wasted."""
    from experiences.workshop_steps.step11_complete import (
        CompleteAgent, CompleteOutboundAgent)
    for cls in (CompleteAgent, CompleteOutboundAgent):
        doc = json.loads(cls()._render_swml())
        ai = [s["ai"] for s in doc["sections"]["main"]
              if isinstance(s, dict) and "ai" in s][0]
        titles = [s.get("title")
                  for s in ai["prompt"]["contexts"]["default"]["pom"]]
        assert "Camera Limits" not in titles, cls.__name__


# --- 3. the browser half ---------------------------------------------------

def test_widget_ships_a_self_view():
    assert 'className = "scw-self"' in _WIDGET
    assert "attachSelfView" in _WIDGET


def test_self_view_is_always_muted():
    """It is this browser's own microphone coming back. Unmuting it is an
    instant feedback loop."""
    idx = _WIDGET.index("function attachSelfView")
    body = _WIDGET[idx:idx + 900]
    assert "muted = true" in body


def test_self_view_hides_when_there_is_no_camera():
    """An empty black rectangle in the corner reads as a bug, not as "you have
    no camera"."""
    idx = _WIDGET.index("function attachSelfView")
    body = _WIDGET[idx:idx + 900]
    assert "getVideoTracks" in body
    assert "hidden = true" in body


def test_self_view_survives_the_teardown_sweep():
    """resetToIdle() removes every <video> in the pane that is not ours. The
    self-view is ours; without this guard it is deleted after one call and
    never comes back."""
    idx = _WIDGET.index("function resetToIdle")
    body = _WIDGET[idx:idx + 1400]
    assert "state.selfVideo" in body, "self-view not exempted from the sweep"
    assert "!== state.selfVideo" in body


def test_self_view_is_released_between_calls():
    idx = _WIDGET.index("function resetToIdle")
    body = _WIDGET[idx:idx + 1400]
    assert "state.selfVideo.srcObject = null" in body, (
        "camera stays held and the next call opens on a frozen frame")


def test_self_view_is_styled_as_mirrored_picture_in_picture():
    idx = _WORKSHOP_HTML.index(".scw-video video.scw-self")
    rule = _WORKSHOP_HTML[idx:_WORKSHOP_HTML.index("}", idx)]
    assert "position: absolute" in rule
    assert "scaleX(-1)" in rule, "an unmirrored self-view reads as broken"


def test_the_pane_can_position_the_self_view():
    """Absolute positioning needs a positioned ancestor; without this the
    self-view escapes to the page corner."""
    idx = _WORKSHOP_HTML.index("  .scw-video {")
    rule = _WORKSHOP_HTML[idx:_WORKSHOP_HTML.index("}", idx)]
    assert "position: relative" in rule


def test_the_finale_still_negotiates_video():
    """All of the above is dead weight on an audio-only call."""
    assert "video: true" in _WIDGET
    assert "negotiateVideo: true" in _WIDGET
