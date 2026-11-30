"""Offline harness that runs a whole Pathfinder navigation with no call.

The navigator and the phone tree are both served by this process, so a real
run can be played end to end by wiring one's output into the other's input:

    IVR announcement -> classify -> navigator tool -> send_digits -> IVR

Only the classification step is stood in for, because that is the one job the
model owns on a live call. The stand-in is deliberately literal (it reads the
announcement text; it never consults the tree), so everything the test proves
about routing is proven about the real scorer, not about this file.

Not a test module itself — test_pathfinder.py drives it.
"""
import re

from experiences.pathfinder import runlog
from experiences.pathfinder.trees import get_tree

# "press 1", "press 1 to ...", "1 for ..." — enough to read the menus in
# trees.py the way a transcript would present them.
_OPTION_RE = re.compile(
    r"(?:for|to)\s+([^,.]{3,60}?),?\s*press\s+([0-9*#])"
    r"|press\s+([0-9*#])\s+(?:for|to)\s+([^,.]{3,60})",
    re.IGNORECASE)

_HUMAN_HINTS = ("this is ", "how can i help", "are you calling about")
_RECORDED_OPENERS = ("thank you for calling", "you have reached", "welcome to")


def classify(say: str) -> tuple[str, dict]:
    """Stand in for the model: name the tool a listener would call, and its
    arguments, from the announcement text alone."""
    low = say.lower()
    options = []
    for m in _OPTION_RE.finditer(say):
        label, digit = (m.group(1), m.group(2)) if m.group(2) else (m.group(4), m.group(3))
        options.append(f"{digit}:{label.strip()}")
    if options:
        return "menu_complete", {"heard_options": options}
    # A live human gives a short personal greeting; recorded audio opens with
    # one of the stock phrases. Same rule the navigator's step text states.
    if any(h in low for h in _HUMAN_HINTS) and not any(
            low.startswith(o) for o in _RECORDED_OPENERS):
        return "human_answered", {"greeting": say}
    if "leave a message" in low:
        return "voicemail_detected", {"heard": say}
    return "ivr_wait", {"heard": say}


def _digits_from(actions: list) -> str:
    """Pull the digits out of whatever send_digits SWML the handler emitted."""
    for action in actions:
        swml = action.get("SWML") if isinstance(action, dict) else None
        if not isinstance(swml, dict):
            continue
        for verb in swml.get("sections", {}).get("main", []):
            if isinstance(verb, dict) and "send_digits" in verb:
                return str(verb["send_digits"].get("digits", ""))
    return ""


def run(navigator, ivr, tree_key: str, job_id: str = "RUN-sim", max_turns: int = 12) -> dict:
    """Play a full run. Returns the transcript, the digits pressed, and the
    terminal tool that ended it (or '' if the turn budget ran out)."""
    tree = get_tree(tree_key)
    navigator.store_goal(job_id, tree["goal"])
    runlog.start(job_id, tree_key, tree["goal"]["goal_label"])

    nav_fns = navigator._tool_registry.get_all_functions()
    ivr_fn = ivr._tool_registry.get_all_functions()["caller_pressed"].handler

    class _Sink:
        def __init__(self): self.gd = {}; self.prompt = ""
        def set_global_data(self, d): self.gd.update(d)
        def set_prompt_text(self, text): self.prompt = text
        def add_hints(self, h): pass

    nav_sink = _Sink()
    navigator._inject_goal({"job_id": job_id}, {}, {}, nav_sink)
    nav_gd = dict(nav_sink.gd)

    ivr_sink = _Sink()
    ivr._inject_tree({"tree": tree_key}, {}, {}, ivr_sink)
    ivr_gd = dict(ivr_sink.gd)

    transcript, pressed, outcome = [], [], ""
    say = ivr_gd["current_say"]

    for _turn in range(max_turns):
        transcript.append(say)
        tool, args = classify(say)
        result = nav_fns[tool].handler(args, {"global_data": nav_gd})
        payload = result.to_dict()
        actions = payload.get("action", []) or []
        for action in actions:
            if isinstance(action, dict) and "set_global_data" in action:
                nav_gd.update(action["set_global_data"])

        if tool in ("human_answered", "voicemail_detected", "dead_end"):
            outcome = tool
            break

        digits = _digits_from(actions)
        if digits:
            pressed.append(digits)
        # Silence (ivr_wait) is a turn too: the tree re-reads or moves on
        # exactly as it would for a caller who pressed nothing.
        ivr_result = ivr_fn({"digits": digits}, {"global_data": ivr_gd})
        for action in ivr_result.to_dict().get("action", []) or []:
            if isinstance(action, dict) and "set_global_data" in action:
                ivr_gd.update(action["set_global_data"])
        say = ivr_gd["current_say"]

    return {"transcript": transcript, "pressed": pressed, "outcome": outcome,
            "nav": nav_gd.get("nav", {}), "job_id": job_id}
