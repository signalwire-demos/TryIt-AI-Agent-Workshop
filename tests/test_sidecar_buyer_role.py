"""The Sales Copilot's AI buyer must answer as a buyer, never as an assistant.

The whole demo depends on one role assignment: the visitor is the sales REP,
and the AI on the far leg is the CUSTOMER. The coach's value proposition
("the model whispers the counter to the rep") is incoherent if the AI opens
the call by offering to help, because that casts the visitor as the customer
and inverts the demo in its first turn.

The plumbing was always right -- `answer -> ai_sidecar -> connect(customer)`
with `customer_role: local-caller`, matching the reference demo's tested
topology. What was missing was any instruction about HOW the buyer answers
the phone, so a flat-prompted LLM improvised an assistant-style greeting.
These tests pin the first turn so it cannot drift back.
"""
import json

import pytest


def make_customer(tmp_path):
    import db as dbmod
    dbmod.init_db(f"sqlite:///{tmp_path}/t.db")
    from experiences.sidecar_customer.agent import SidecarCustomerAgent
    return SidecarCustomerAgent()


@pytest.fixture()
def customer_swml(tmp_path):
    agent = make_customer(tmp_path)
    return json.loads(agent._render_swml())


def _ai_params(swml):
    for verb in swml["sections"]["main"]:
        if "ai" in verb:
            return verb["ai"].get("params") or {}
    raise AssertionError("no `ai` verb in the buyer's SWML")


def _prompt_text(swml):
    for verb in swml["sections"]["main"]:
        if "ai" in verb:
            return json.dumps(verb["ai"].get("prompt"))
    raise AssertionError("no `ai` verb in the buyer's SWML")


# -- the first turn is deterministic --------------------------------------

def test_buyer_has_a_static_greeting(customer_swml):
    """Without this the model invents the opening, and 'How can I help you?'
    is the single most likely thing it invents -- which hands the sales role
    to the AI and the customer role to the visitor."""
    params = _ai_params(customer_swml)
    assert params.get("static_greeting"), (
        "the AI buyer must answer with a fixed greeting, not an improvised one")


def test_the_greeting_identifies_the_buyer_by_name(customer_swml):
    greeting = _ai_params(customer_swml)["static_greeting"].lower()
    assert "jordan" in greeting


def test_the_greeting_never_offers_help(customer_swml):
    """The tell-tale assistant opening. A buyer who answers their own phone
    does not offer to help the person who called them."""
    greeting = _ai_params(customer_swml)["static_greeting"].lower()
    for tell in ("how can i help", "how may i help", "how can i assist",
                 "what can i do for you", "thanks for calling",
                 "how may i assist"):
        assert tell not in greeting, f"assistant-style opening in greeting: {tell!r}"


# -- the prompt states the direction of the call --------------------------

def test_prompt_says_the_rep_called_the_buyer(customer_swml):
    """The buyer must know it RECEIVED the call. Without the direction stated,
    the model has no reason to prefer the buyer's seat over the seller's."""
    text = _prompt_text(customer_swml).lower()
    assert any(p in text for p in ("called you", "calling you", "you answered",
                                  "reached out to you", "your phone")), (
        "the buyer's prompt never establishes that the rep called them")


def test_prompt_forbids_acting_as_the_salesperson(customer_swml):
    text = _prompt_text(customer_swml).lower()
    assert any(p in text for p in ("never act as", "do not act as",
                                   "not a salesperson", "never sell",
                                   "do not sell", "never offer to help")), (
        "nothing stops the buyer from drifting into the seller's role")


# -- what must NOT regress ------------------------------------------------

def test_buyer_still_pushes_back(customer_swml):
    """The demo is worthless if the buyer just agrees; the coach has nothing
    to counter."""
    text = _prompt_text(customer_swml).lower()
    assert "objection" in text


def test_buyer_stays_in_character(customer_swml):
    text = _prompt_text(customer_swml).lower()
    assert "never break character" in text


def test_buyer_keeps_its_post_prompt(tmp_path):
    # The finale review reads the buyer's side of the call.
    assert make_customer(tmp_path).get_post_prompt()


def test_buyer_keeps_the_server_side_call_cap(customer_swml):
    dumped = json.dumps(customer_swml)
    assert "max_duration" in dumped and "300" in dumped


# -- ACME must be spoken, and heard, correctly ----------------------------

def test_buyer_pronounces_acme(customer_swml):
    """Without help the buyer's TTS mangles the all-caps token and the
    sidecar's ASR transcribes the result as "AssiME"/"Assami", which then
    drives lookup_competitor("Assami") -> "No file on 'Assami'". The
    competitor is the pivot of the whole objection script, so it has to be
    both said and heard as ACME.

    "Ack-me" is the SDK's own documented example for this exact word.
    """
    for verb in customer_swml["sections"]["main"]:
        if "ai" in verb:
            rules = verb["ai"].get("pronounce") or []
            break
    else:
        raise AssertionError("no `ai` verb in the buyer's SWML")

    acme = [r for r in rules if str(r.get("replace", "")).upper() == "ACME"]
    assert acme, f"no ACME pronunciation rule; pronounce={rules}"
    assert acme[0].get("with"), "the ACME rule has no phonetic replacement"


def test_acme_is_biased_in_the_sidecar_asr_hints():
    """The coach transcribes both legs, so its ASR needs the same vocabulary
    bias -- otherwise the insight text quotes a competitor that does not
    exist."""
    from experiences.sidecar.agent import SIDECAR_ASR_HINTS
    upper = {h.upper() for h in SIDECAR_ASR_HINTS}
    assert "ACME" in upper
    # The phonetic form is what the TTS actually emits, so the recognizer
    # should expect it too.
    assert any("ACK" in h.upper() for h in SIDECAR_ASR_HINTS), (
        "the phonetic spelling the TTS speaks is not in the ASR hints")
