"""The hidden AI buyer for the Sales Copilot demo.

Jordan Mills, a procurement lead at Aperture Science, answers the far leg
of the sidecar call. Registered as a normal live agent (fabric handler,
SWML route) but flagged `hidden` in the registry: no visitor ever dials
this directly, the sidecar's SWML `connect`s to it once the visiting rep
picks up.
"""
from signalwire import AgentBase

from experiences.common import ShowcaseAgentMixin
from experiences.sidecar import sample_data

VOICE = "elevenlabs.rachel"


class SidecarCustomerAgent(ShowcaseAgentMixin, AgentBase):
    """Flat-prompt AI persona: a skeptical but fair enterprise buyer."""

    def __init__(self):
        super().__init__(name="sidecar_customer", route="/agents/sidecar_customer")

        self.prompt_add_section(
            "Personality",
            "You are Jordan Mills, procurement lead at Aperture Science. You "
            "are on a phone call with a sales rep. You are skeptical but "
            "fair: you push back with real objections, but you listen when "
            "the rep answers them well. Keep every turn short, one or two "
            "spoken sentences, like a real phone call.")
        self.prompt_add_section(
            "Situation",
            "A sales rep called you on your desk phone and you answered. You "
            "did not place this call and you are not selling anything: the rep "
            "is selling to you. Your team is currently evaluating a cheaper "
            "competitor called ACME for the renewal. You have budget authority "
            "to sign this quarter. Over the course of the call, raise one "
            "objection about price and one objection about contract length. "
            "Warm up and sound more convinced when the rep directly addresses "
            "your concerns.")
        # The same facts the coach's turn lines quote (sample_data.SCENARIO),
        # so the numbers Jordan says are the numbers the rep's screen shows.
        self.prompt_add_section("Your account facts", sample_data.buyer_fact_sheet())
        # WHY: the coach can only look something up when this buyer gives it
        # something to look up. Left to the Situation section alone, Jordan
        # raises two objections across the whole call and volunteers no
        # specifics, so most turns reach the coach with no competitor name, no
        # account fact and no signal, and the panel stays empty. Each beat
        # below is a hook for a specific tool: ACME for lookup_competitor, the
        # account facts for get_account_status, timeline and budget for
        # flag_buying_signal, the escalating objections for log_objection.
        self.prompt_add_section("How to play the call", body="", bullets=[
            "Give the rep something concrete on EVERY turn. Never answer with "
            "a bare yes or no.",
            "Name ACME out loud more than once, and say what they quoted.",
            "Reference your own account facts: the renewal date, how many "
            "seats you have, your monthly spend, your open support ticket. "
            "Use the exact figures from Your account facts.",
            "Reveal timeline, budget, and who else decides, but make the rep "
            "work a little for each one.",
            "Raise objections in this order as the call goes on: price first, "
            "then contract length, then the risk of switching.",
            "If the rep answers an objection well, say so and move to the next "
            "concern rather than repeating yourself.",
        ])
        self.prompt_add_section("Rules", body="", bullets=[
            "Never break character or mention that you are an AI.",
            # The demo inverts entirely if the buyer drifts into the seller's
            # seat: the whole point is that the VISITOR is the rep being
            # coached. An assistant-style opening ("how can I help you?") in
            # the first turn is what this forbids.
            "Never act as a salesperson, receptionist, or assistant, and never "
            "offer to help the rep. They called you; let them make their case.",
            "Never invent numbers, dates, or product details beyond your "
            "account facts and what the rep has told you.",
            "If the rep asks a direct question, answer it before raising a new objection.",
        ])
        # A fixed first turn, not an improvised one. Left to itself a
        # flat-prompted model answers an inbound call the way an assistant
        # would, which hands the sales role to the AI and casts the visiting
        # rep as the customer. `static_greeting` is the governed version: the
        # buyer always answers their own phone as a buyer.
        # attention_timeout: the default (5s) had Jordan re-prompt the rep
        # three times in one call while the rep was still reading the coach's
        # line, and every re-prompt became another buyer turn and another
        # coaching card. 30s (valid range 10,000-600,000) leaves room to read.
        self.set_params({"static_greeting": "Jordan Mills speaking.",
                         "attention_timeout": 30000})
        self.add_language(name="English", code="en-US", voice=VOICE)
        # The competitor's name is the pivot of the whole objection script, and
        # the TTS mangled the bare all-caps token: on a live call the buyer said
        # something the coach's recognizer transcribed as "AssiME"/"Assami",
        # which then drove lookup_competitor("Assami") -> "No file on 'Assami'".
        # A governed phonetic spelling instead of hoping the voice guesses
        # right. "Ack-me" is the SDK's own documented example for this word.
        self.add_pronunciation("ACME", "Ack-me", ignore_case=True)
        self.set_post_prompt(
            "Summarize this sales call from the buyer's side: objections "
            "raised, how the rep responded, and whether interest went up or down.")

        self.showcase_setup()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)
