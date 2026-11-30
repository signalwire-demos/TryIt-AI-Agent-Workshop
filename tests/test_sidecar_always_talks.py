"""The coach must hand the rep a usable line on every single turn.

Prod, 2026-08-07, with the liveness panel live: the rail read "Passed over 8
turns". The transport was fine and the coach was reading every turn -- it just
chose silence eight times running. That is a working pipeline delivering
nothing, which is worse than a broken one because it looks fine.

The old prompt tried to argue the model out of it: "Silence is the failure
mode", "Two consecutive sidecar_skip calls is a defect. Three is a critical
bug." It lost, 8-0. Arguing with a model about when it may opt out still leaves
the opt-out on the table, and gpt-4o-mini took it. `sidecar_skip` is built into
the ai_sidecar verb -- it is never declared in our SWAIG functions, so it
cannot be removed from the toolset -- which leaves exactly one lever: the
prompt must grant it no permitted use at all.

The requirement is a script at every turn: something to SAY or something to
PROBE, so the rep is never left holding a dead panel on their turn to speak.
"""
import os
import re

import pytest

from experiences.sidecar.agent import SIDECAR_PROMPT


def test_the_prompt_never_authorises_silence():
    """No conditional permission to skip. Any 'only allowed when' construction
    is an opt-out the model will find and take."""
    permissive = [
        "ONLY allowed when",
        "only allowed when",
        "narrow exception",
    ]
    found = [p for p in permissive if p in SIDECAR_PROMPT]
    assert not found, (
        f"prompt still carves out a case for staying silent: {found}")


def test_the_prompt_forbids_the_builtin_skip_tool_outright():
    """It has to be NAMED to be forbidden -- the verb offers it whether or not
    we declare it, so a prompt that simply omits it leaves it available."""
    assert "sidecar_skip" in SIDECAR_PROMPT, (
        "the built-in skip tool is not mentioned, so nothing forbids it")
    assert re.search(r"never call `?sidecar_skip", SIDECAR_PROMPT, re.I), (
        "sidecar_skip is mentioned but never explicitly forbidden")


def test_every_turn_must_produce_exactly_one_insight():
    assert re.search(r"every tick.{0,80}exactly one `?insight", SIDECAR_PROMPT,
                     re.I | re.S), (
        "the prompt does not state the one-insight-per-tick rule")


def test_an_insight_must_be_a_usable_script_not_a_note():
    """'Anchor on total cost of ownership' is advice the rep still has to
    translate mid-call. A line they can say, or a question they can ask, is
    not."""
    assert 'Say: "' in SIDECAR_PROMPT, "no Say: script shape specified"
    assert 'Ask: "' in SIDECAR_PROMPT, "no Ask: probe shape specified"


def test_the_dead_air_cases_each_get_an_instruction():
    """These are the situations where a coach is tempted to stay silent, which
    leaves the rep with dead air. Each needs a positive instruction."""
    lowered = SIDECAR_PROMPT.lower()
    for case in ("acknowledgement", "rep is speaking", "silence"):
        assert case in lowered, f"no guidance for the '{case}' case"


def test_the_pairing_rule_survives():
    """A tool call whose result never reaches the rep is a wasted turn; this
    rule predates the rewrite and must not be lost in it."""
    assert re.search(r"tool.{0,40}→.{0,40}insight", SIDECAR_PROMPT), (
        "the tool-call-then-insight pairing rule is gone")


def test_the_model_is_overridable_without_a_code_change():
    """Prompt discipline is the fix; a stronger model is the escape hatch if
    the mini tier keeps under-complying. Recovering from that must not need a
    code edit and a redeploy."""
    from experiences.sidecar import agent as mod
    assert hasattr(mod, "SIDECAR_MODEL"), (
        "no SIDECAR_MODEL knob: raising the tier means editing source")


def test_swml_still_carries_the_prompt_and_every_tool(tmp_path):
    """Whatever the prompt says, the verb still has to render."""
    import db as dbmod
    dbmod.init_db(f"sqlite:///{tmp_path}/a.db")
    from experiences.sidecar.agent import SidecarCoachAgent
    swml = SidecarCoachAgent()._render_swml()
    assert '"ai_sidecar"' in swml
    for tool in ("lookup_competitor", "get_account_status", "flag_buying_signal",
                 "log_objection", "schedule_followup", "escalate_to_supervisor"):
        assert tool in swml, f"{tool} missing from the rendered verb"
