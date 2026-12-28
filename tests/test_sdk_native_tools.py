"""signalwire-sdk 3.5.1 through 3.18.2 still omit get_visual_input from their reserved
tool names, so a step whitelisting it fails validation and the workshop
finale's video route renders no prompt at all. experiences.common patches the
SDK's set at import; these pin the patch and the SDK version it exists for.
"""
import json

import signalwire
from signalwire.core import contexts

import experiences.common  # noqa: F401  (applies the patch)


def test_sdk_is_at_least_the_floor():
    """requirements.txt sets a floor, not a pin: deploys (and the nightly SDK
    drift redeploy) pick up the newest release at or above it."""
    from importlib.metadata import version
    installed = tuple(int(p) for p in version("signalwire-sdk").split(".")[:3])
    assert installed >= (3, 18, 2)


def test_get_visual_input_is_reserved_alongside_the_sdk_defaults():
    assert {"next_step", "change_context", "gather_submit",
            "get_visual_input"} <= contexts.RESERVED_NATIVE_TOOL_NAMES


def test_patch_is_idempotent():
    before = contexts.RESERVED_NATIVE_TOOL_NAMES
    experiences.common._allow_platform_native_tools()
    assert contexts.RESERVED_NATIVE_TOOL_NAMES == before


def test_the_video_finale_renders_its_vision_step():
    from experiences.workshop_steps.step11_complete import CompleteVideoAgent
    doc = json.loads(CompleteVideoAgent()._render_swml())
    ai = next(s["ai"] for s in doc["sections"]["main"] if "ai" in s)
    assert "prompt" in ai
    steps = ai["prompt"]["contexts"]["default"]["steps"]
    vision = next(st for st in steps if st["name"] == "vision")
    assert "get_visual_input" in vision["functions"]
