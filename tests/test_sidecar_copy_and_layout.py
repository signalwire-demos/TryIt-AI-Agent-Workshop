"""The Sales Copilot page must not say the same thing three times, and must not
lean on acronyms a first-time viewer has to decode.

Three redundancies were visible on screen at once:

1. The newest insight rendered twice, adjacently: addInsight() set the hero text
   AND unshifted the same string into the history list. "Coach says" and
   "Insight history" showed identical text.
2. The hero paragraph, the first feature blurb, and the positioning pull-quote
   all said "a coach only the rep can hear" in different words.
3. The console kicker said "the model asks, your code decides" and the body
   immediately repeated "and your code decides every outcome".

Acronyms on screen with no expansion: CRM, MRR, NPS. Plus `ai_sidecar`, an
internal verb name exposed to a cold audience, which the writing guide
forbids without saying what it does first.
"""
import pathlib
import re

_ROOT = pathlib.Path(__file__).resolve().parent.parent
_APP_JS = (_ROOT / "web" / "sidecar" / "app.js").read_text()
_CONSOLE = (_ROOT / "templates" / "_console.html").read_text()
_PARTIAL = (_ROOT / "templates" / "partials" / "sidecar_content.html").read_text()
_REGISTRY = (_ROOT / "experiences" / "registry.py").read_text()
_AGENT = (_ROOT / "experiences" / "sidecar" / "agent.py").read_text()


def _sidecar_entry() -> str:
    """The registry dict literal for the sidecar experience."""
    i = _REGISTRY.index('"key": "sidecar"')
    # Next entry starts at the following '"key":' at the same nesting.
    j = _REGISTRY.find('"key": "', i + 10)
    return _REGISTRY[i:j if j != -1 else len(_REGISTRY)]


# --- redundancy -----------------------------------------------------------

def test_history_excludes_the_insight_already_in_the_hero():
    """The hero shows the current insight; the history must show only earlier
    ones, or the newest string renders twice side by side."""
    start = _APP_JS.index("function renderLog(")
    src = _APP_JS[start:_APP_JS.index("\n    function ", start + 1)]
    assert re.search(r"insights\s*\.\s*slice\s*\(\s*1\s*\)", src), (
        "renderLog still renders the whole insights array, so the hero's "
        "current insight is repeated as the first history entry")


def test_console_body_does_not_repeat_the_kicker():
    """The kicker already says the model asks and your code decides."""
    assert "your code decides every" not in _CONSOLE, (
        "console body repeats the kicker's 'your code decides'")


def test_sidecar_positioning_adds_information_instead_of_repeating():
    """The pull-quote slot is required for every experience by
    tests/test_registry_features.py, so it stays. What it must not do is restate
    the tagline and the first feature blurb a third time, which is what "The
    model whispers the counter to the rep. It never speaks on the call and the
    customer never hears it." did while sitting directly under both of them.
    """
    entry = _sidecar_entry()
    m = re.search(r'"positioning":\s*((?:\s*"(?:[^"\\]|\\.)*")+)', entry)
    assert m, "sidecar lost its positioning line; every experience needs one"
    text = " ".join(re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))).lower()
    for phrase in ("whispers the counter", "never hears it",
                   "only the rep can hear", "never speaks on the call"):
        assert phrase not in text, (
            f"positioning still restates the tagline: {phrase!r}")


# --- acronyms and internal names -----------------------------------------

_BARE_ACRONYMS = ["CRM", "MRR", "NPS", "TCO"]


def test_no_bare_acronyms_in_the_feature_copy():
    entry = _sidecar_entry()
    found = [a for a in _BARE_ACRONYMS if re.search(rf"\b{a}\b", entry)]
    assert not found, f"unexpanded acronyms in the sidecar feature copy: {found}"


def test_no_bare_acronyms_in_visitor_facing_agent_strings():
    """Tool descriptions render verbatim in the playbook, and the prompt's own
    example insights plus the rebuttal data are what "Coach says" displays.

    The prompt really did instruct the model to write "Anchor on TCO, not seat
    cost.", so this covers prompt text, not just tool metadata.

    Excluded on purpose: _build_asr_hints() exists so the recognizer hears these
    abbreviations when a caller says them aloud and is never displayed; comments
    and docstrings are not shipped to the screen either.
    """
    body = _AGENT
    hs = body.find("def _build_asr_hints")
    if hs != -1:
        he = body.find("\ndef ", hs + 10)
        body = body[:hs] + body[he if he != -1 else len(body):]
    body = re.sub(r'(?m)^\s*#.*$', '', body)
    body = re.sub(r'""".*?"""', '', body, flags=re.S)
    found = sorted({a for a in _BARE_ACRONYMS if re.search(rf"\b{a}\b", body)})
    assert not found, f"unexpanded acronyms in visitor-facing strings: {found}"


def test_the_internal_verb_name_is_not_shown_raw():
    """`ai_sidecar` is an implementation name. Say what it does instead."""
    assert "ai_sidecar" not in _sidecar_entry(), (
        "the ai_sidecar verb name is exposed in visitor-facing copy")


# --- layout: fewer identical boxes ---------------------------------------

def test_coach_hero_is_not_just_another_card():
    """It is the one thing the demo exists to show. Sharing the generic .card
    chrome with five neighbours is what made the page read as box soup."""
    m = re.search(r'<div[^>]*id="coach-hero"[^>]*>', _PARTIAL)
    assert m, "coach-hero element missing"
    cls = re.search(r'class="([^"]*)"', m.group(0))
    classes = cls.group(1).split() if cls else []   # no class attribute is fine
    assert "card" not in classes, (
        f"coach-hero still uses the generic .card box (classes: {classes})")


def test_history_is_not_a_card_wrapping_cards():
    assert 'id="coach-log-card"' not in _PARTIAL or \
        not re.search(r'class="card"[^>]*id="coach-log-card"', _PARTIAL), (
            "the history is still a card containing cards")


def test_feature_blurbs_are_scoped_out_of_the_box_treatment():
    """Explanatory prose does not need a bordered container each."""
    css = (_ROOT / "web" / "styles.css").read_text()
    assert '[data-demo="sidecar"]' in css, (
        "no sidecar-scoped layout rules; global .card changes would regress "
        "every other demo")
