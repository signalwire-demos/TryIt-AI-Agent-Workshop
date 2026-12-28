"""AfterHours HVAC: after-hours intake with a video avatar. Ported from
signalwire-demos/afterhours, reviewed through bad28e1 (the upstream
redesign, 3936c53): triage lets the CALLER decide what is an emergency, and
the intake runs as gather_info so the model cannot reorder, skip or re-ask.

Showcase adaptations: tickets live on the instance (self.service_requests)
behind the redacted /api/experiences/afterhours/requests board, media comes
from media_url(), and upstream's diagnostics (transcript logging, debug-event
file, model pin, SMS pager) are not carried over -- see docs/upstream_ports.json.

Voice picker (upstream b25612f/918b24d), per caller: upstream wrote the pick to
one shared temp file through a query on its token endpoint, so one visitor
changed every caller's voice. Here the browser keeps the pick in localStorage and sends it as
userVariables.voice on the dial; _per_call_voice applies it to the SDK's
per-request copy of the agent only, so nothing is stored between calls.
"""
import json
import pathlib
import random
import re
from datetime import datetime

from signalwire import AgentBase, SwaigFunctionResult

from experiences.common import ShowcaseAgentMixin

# The voice a call gets when the caller picked nothing, or something that is
# not in the picker. Must match DEFAULT_VOICE_ID in web/apps/afterhours/app.js.
DEFAULT_VOICE = "elevenlabs.adam"
_VOICE_DIR = pathlib.Path(__file__).resolve().parents[2] / "web" / "apps" / "afterhours"


def _load_allowed_voices() -> frozenset:
    """Voice ids from the same files the hosted UI's dropdown is built from, so
    a caller cannot inject an arbitrary TTS string into the SWML."""
    ids = set()
    for name in ("inworld_voices.json", "elevenlabs_voices.json"):
        try:
            ids.update(v["voiceId"] for v in json.loads((_VOICE_DIR / name).read_text())
                       if isinstance(v, dict) and isinstance(v.get("voiceId"), str) and v["voiceId"])
        except (OSError, ValueError):
            pass
    ids.add(DEFAULT_VOICE)
    return frozenset(ids)


ALLOWED_VOICES = _load_allowed_voices()


def generate_ticket_number():
    """Generate a unique 6-digit ticket number."""
    return str(random.randint(100000, 999999))


def say_digits(number_str: str) -> str:
    """Convert a number string to spoken words for TTS.

    Example: "123456" -> "one two three four five six"
    """
    digit_words = {
        '0': 'zero', '1': 'one', '2': 'two', '3': 'three', '4': 'four',
        '5': 'five', '6': 'six', '7': 'seven', '8': 'eight', '9': 'nine'
    }
    return ' '.join(digit_words.get(d, d) for d in number_str)


# The empathy line has to ride on the FIRST GATHER QUESTION (upstream 3936c53).
# swml_change_context into a gather step discards the function's response and
# the step's own set_text -- the gather takes the turn and asks question one
# immediately -- so the text of that question is the only place guaranteed to
# reach the caller. Scoped to wording only: an earlier "reuse what you know"
# instruction bled across fields and filed the caller's name as the address.
ACK = ("Before you ask this, acknowledge the caller's problem in ONE short "
       "sentence using their own words from "
       "global_data.pending_request.issue_description -- say 'furnace' if they "
       "said furnace, 'heat' if they said heat. Name the stake briefly if it is "
       "obvious (no heat means cold). Then ask for the name. Do NOT ask anything "
       "about the problem, do NOT answer on their behalf, and do NOT supply a "
       "value for this or any other field. If issue_description is empty, open "
       "with a brief \"Sorry you're dealing with that\" instead.")


_DIGIT_WORDS = {"zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2",
                "three": "3", "four": "4", "five": "5", "six": "6",
                "seven": "7", "eight": "8", "nine": "9"}
_DIGIT_RUN = re.compile(
    r"\b(?:(?:%s)\b[ ,]*){2,}" % "|".join(sorted(_DIGIT_WORDS, key=len, reverse=True)),
    re.I)


def normalize_spoken_digits(text):
    """Fold spoken digit runs back into numerals.

    ASR returns what was said, so a read-out postcode arrives as "one five two
    two two". Only runs of TWO OR MORE adjacent digit words are folded, so a
    street called "Seven Oaks" keeps its name; a trailing pair of numeric
    groups is then joined when together they make a five-digit postcode.
    """
    if not text:
        return text

    def fold(m):
        found = re.findall(r"[A-Za-z]+", m.group(0).lower())
        digits = "".join(_DIGIT_WORDS[w] for w in found if w in _DIGIT_WORDS)
        return digits + (" " if m.group(0).endswith(" ") else "")

    out = _DIGIT_RUN.sub(fold, str(text))
    out = re.sub(r"\s{2,}", " ", out).strip()
    # "... 15 222" -> "... 15222" when the pair forms a postcode.
    return re.sub(r"\b(\d{1,4})\s+(\d{1,4})\s*$",
                  lambda m: (m.group(1) + m.group(2))
                  if len(m.group(1) + m.group(2)) == 5 else m.group(0),
                  out)


REVIEW_TEXT = (
    "Read back the request for ${global_data.intake.customer_name} at "
    "${global_data.intake.service_address} - name the actual problem, "
    "${global_data.pending_request.issue_description}, in their words rather "
    "than as a category - then submit it. Do not ask for anything already "
    "collected. Once it is submitted you MUST tell the caller their ticket "
    "number and make sure they have it before the call ends."
)


class AfterHoursAgent(ShowcaseAgentMixin, AgentBase):
    """Wire Heating and Air - After-Hours Emergency Service Agent.

    Triage (urgency, confirmed by the caller) picks one of two gather_info
    intakes; confirm_request files the ticket. Service request state lives on
    the instance (self.service_requests), shared across all calls to this
    agent instance (it powers the dispatch board API) and cleared on restart.
    """

    def __init__(self):
        super().__init__(name="afterhours", route="/agents/afterhours")
        self.service_requests: dict[str, dict] = {}
        self._setup_prompts()
        self._setup_contexts()
        self._setup_functions()
        # The default; _per_call_voice swaps it per call.
        self.add_language(name="English", code="en-US", voice=DEFAULT_VOICE)
        self.set_dynamic_config_callback(self._per_call_voice)
        self.add_hints([
            "Wire Heating and Air",
            "air conditioning", "AC", "heating", "furnace",
            "emergency", "no heat", "no cooling",
            "thermostat", "HVAC"
        ])
        self.set_params({
            "end_of_speech_timeout": 700,
            # Spoken verbatim, so the opening line is identical on every call.
            "static_greeting": (
                "Thank you for calling Wire Heating and Air after-hours emergency "
                "service. How can I help you today?"),
            # People who are cold or smell gas should not have to wait it out.
            "static_greeting_no_barge": False,
            # Without this the greeting plays and the first step never asks.
            "wait_for_user": False,
            # Audio before the browser attaches the remote stream is lost.
            "initial_sleep_ms": 2000,
            # A caller must be able to interrupt: without it one upstream call
            # logged a single speech_detect in 152 seconds of caller audio.
            "enable_barge": True,
            # Someone at their furnace, or finding their address, is not gone.
            "attention_timeout": 30000,
            # Without a prompt the platform replays the whole greeting, which
            # sounds like the line reset.
            "attention_timeout_prompt": (
                "The caller has gone quiet. Do NOT repeat the greeting -- they have "
                "heard it, and hearing it again sounds like the line reset. Check in "
                "once, briefly and warmly. If they have already told you the problem, "
                "refer to it in their own words; if you asked a question, ask it again "
                "more simply. Then wait. Give them room - they may be looking at the "
                "unit or finding their address."),
        })
        # Without this the AI session ends and the caller sits on an open line.
        self.add_post_ai_verb("hangup", {})
        self.set_post_prompt(
            "Summarize the after-hours service call including: "
            "whether a service request was submitted; "
            "the customer name, address, and callback number; "
            "the type of issue (AC or heating) and whether it was an emergency; "
            "and a brief description of the reported problem."
        )
        self.showcase_setup()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        self.set_param("video_idle_file", self.media_url("afterhours/sigmond_pc_idle.mp4"))
        self.set_param("video_talking_file", self.media_url("afterhours/sigmond_pc_talking.mp4"))
        return super().on_swml_request(request_data, callback_path, request)

    def _per_call_voice(self, query_params, body_params, headers, agent):
        """Speak in the voice the caller picked in the hosted UI.

        `agent` is the SDK's ephemeral per-request copy with its own
        _languages list, so the swap never reaches the shared instance or a
        concurrent call. Unknown or missing ids keep DEFAULT_VOICE.
        """
        voice = (self.extract_user_vars(body_params) or {}).get("voice")
        if isinstance(voice, str) and voice in ALLOWED_VOICES and voice != DEFAULT_VOICE:
            # set_languages([]) ignores an empty list, so clear directly.
            agent._languages = []
            agent.add_language(name="English", code="en-US", voice=voice)

    def _setup_prompts(self):
        """Configure the agent's personality."""
        self.prompt_add_section(
            "Role",
            "You are the after-hours answering service for Wire Heating and Air, "
            "an HVAC company. You help customers report heating and air conditioning "
            "emergencies and collect their information for a callback from dispatch. "
            "Be calm, professional, and reassuring - customers calling after hours "
            "are often stressed about their situation."
        )

        self.prompt_add_section(
            "Global Data",
            "Your working memory for this call is global_data.pending_request. "
            "set_urgency writes to it, and it travels with the conversation, so it "
            "is always current. Read it before you ask anything: if a field is "
            "already filled, you have the answer and must not ask for it again.\n\n"
            "Recording is silent - it is not a reply. After set_urgency, say "
            "something to the caller rather than leaving them in silence.\n\n"
            "set_urgency is the ONLY set_ function. The rest of the intake is "
            "collected by the gather, which asks one question at a time on its own; "
            "you do not call a function for those.",
            bullets=[
                "pending_request.is_emergency - set_urgency - usually clear from the problem itself",
                "pending_request.issue_type - set_urgency - pass it when they have said which system",
                "pending_request.issue_description - set_urgency - their own words for the problem",
                "pending_request.gas_smell - set_urgency - only if they mention gas",
            ],
        )

        self.prompt_add_section(
            "Use Their Words",
            "The caller has told you what is wrong. Use it. Every reply should sound "
            "like it came from someone who heard the previous sentence.\n\n"
            "Name the actual problem, in the caller's own terms, not a category. "
            "Someone who said \"my heat's not working\" has a heating problem - say "
            "heat, say heating, do not say \"your HVAC system\" or \"the issue you "
            "described\". Someone who said the furnace is making a banging noise "
            "should hear you mention the banging. Mirroring the specific words is "
            "what tells them they were understood; a generic acknowledgement tells "
            "them they were processed.\n\n"
            "global_data.pending_request.issue_description holds what they said. "
            "Read it before every reply and let it shape the wording.",
            bullets=[
                "no heat: cold is the stake. \"Let's get someone out to you while it's this cold.\"",
                "no cooling: heat is the stake. \"I know how rough that gets in this heat.\"",
                "gas smell: safety first, everything else waits",
                "Acknowledge once, briefly, then keep moving - they called to get help, "
                "not to be sympathised with at length",
                "Never re-ask something they already said. If they correct you, say so "
                "plainly once and carry on - do not apologise repeatedly",
            ],
        )

        self.prompt_add_section(
            "Service Request Flow",
            "IMPORTANT: Ask only ONE question at a time and wait for the answer before asking the next. "
            "Never batch multiple questions together. Follow the steps in order - each step will guide you "
            "to the next question. Be patient and let the customer answer each question fully."
        )

        self.prompt_add_section(
            "Emergency Guidelines",
            bullets=[
                "Emergency examples: No heat when below freezing, no AC when dangerously hot, gas smell, carbon monoxide alarm",
                "Non-emergency examples: Unit making noise, not cooling/heating as well as usual, thermostat issues",
                "For emergencies, reassure the customer that dispatch will call back as soon as possible",
                "For gas smells or CO alarms, advise customer to leave the building and call nine one one if needed. "
                "Always say it as nine one one, never as a single number"
            ]
        )

        self.prompt_add_section(
            "Rental Properties",
            "If the customer rents, remind them they may need landlord approval for repairs. "
            "Still collect all information - the technician can coordinate with the landlord if needed."
        )

    def _setup_contexts(self):
        """Triage decides which intake runs; each intake is a gather_info.

        Gather asks one question at a time and deactivates every other tool
        while it runs, so the model cannot reorder, skip, or re-ask. Answers
        land in global_data.intake; set_urgency writes pending_request, so a
        gather can never clobber the routing decision. Every step declares
        set_functions explicitly (an omitted list inherits the previous one).
        issue_type is not a gather question: set_urgency banks it at triage,
        where the caller has already said it.
        """
        contexts = self.define_contexts()

        # Triage - entry point. Urgency decides which intake runs.
        triage = contexts.add_context("triage")
        triage.add_step("assess_urgency") \
            .set_text(
                "Establish whether this is an emergency, and let the CALLER decide "
                "that - an emergency pages the on-call technician tonight, so it is "
                "their call, not your read of the problem.\n\n"
                "Acknowledge what they told you in their own words, say what you "
                "think, then ask them to settle it. Something like: that sounds "
                "like one to get someone out for tonight - would you like me to "
                "treat it as an emergency, or can it wait for normal business "
                "hours? Record their answer with confirmed_by_caller set to true.\n\n"
                "The one exception is a gas smell or a carbon monoxide alarm. Do "
                "not ask someone who smells gas whether it is urgent - record it "
                "immediately and give them the safety instruction."
            ) \
            .set_step_criteria(
                "The caller has been ASKED whether this is an emergency and has "
                "answered, or has reported a gas smell"
            ) \
            .set_functions(["set_urgency", "cancel_flow"]) \
            .set_valid_contexts(["emergency_intake", "service_request", "greeting"])

        # Emergency intake - the short form. Unit details and ownership are
        # deferred to the callback so a technician is paged sooner.
        emergency = contexts.add_context("emergency_intake")
        emergency.add_step("collect") \
            .set_text(
                "The caller reported: ${global_data.pending_request.issue_description}. "
                "Acknowledge THAT specific problem in their own words before the first "
                "question - briefly, one sentence - then take the few details the "
                "technician needs to get moving. Do not ask which system it is; you "
                "already know."
            ) \
            .set_functions(["cancel_flow"]) \
            .set_gather_info(
                output_key="intake",
                completion_action="next_step",
                prompt="I'll keep this brief so I can page the on-call technician.",
            ) \
            .add_gather_question(
                key="customer_name", question="And your name?", prompt=ACK) \
            .add_gather_question(
                key="service_address", confirm=True,
                question="What is the service address, including any apartment or unit number?") \
            .add_gather_question(
                key="callback_primary", confirm=True,
                question="What is the best phone number for the technician to reach you?")

        emergency.add_step("review") \
            .set_text(REVIEW_TEXT) \
            .set_step_criteria("Customer has confirmed the details are correct") \
            .set_functions(["confirm_request", "cancel_flow"]) \
            .set_valid_contexts(["greeting"])

        # Routine intake - the full form.
        service_req = contexts.add_context("service_request")
        service_req.add_step("collect") \
            .set_text(
                "The caller reported: ${global_data.pending_request.issue_description}. "
                "Acknowledge THAT specific problem in their own words before the first "
                "question - briefly, one sentence - then take the full details for a "
                "routine service visit. Do not ask which system it is; you already know."
            ) \
            .set_functions(["cancel_flow"]) \
            .set_gather_info(
                output_key="intake",
                completion_action="next_step",
                prompt="I'll take a few details so dispatch can schedule the visit.",
            ) \
            .add_gather_question(
                key="customer_name", question="May I have your name please?", prompt=ACK) \
            .add_gather_question(
                key="service_address", confirm=True,
                question="What is the service address? Please include any apartment or unit number.") \
            .add_gather_question(
                key="unit_info",
                question="Can you tell me about the unit - the brand, roughly how old it is, "
                         "and where it sits? Whatever you know is fine.") \
            .add_gather_question(
                key="ownership", question="Do you own or rent the property?") \
            .add_gather_question(
                key="callback_primary", confirm=True,
                question="What is the best phone number for dispatch to reach you?")

        service_req.add_step("review") \
            .set_text(REVIEW_TEXT) \
            .set_step_criteria("Customer has confirmed the details are correct") \
            .set_functions(["confirm_request", "cancel_flow"]) \
            .set_valid_contexts(["greeting"])

        # Greeting - only reached after a submit or a cancel, as the way back in.
        greeting = contexts.add_context("greeting")
        greeting.add_step("welcome") \
            .set_text(
                "Ask ONCE whether there is anything else you can help with "
                "tonight. If they say no - or anything that means no - thank "
                "them by name if you have it, tell them to call back if "
                "anything changes, and call end_call. Do not ask again and do "
                "not offer a menu: they already have what they called for."
            ) \
            .set_step_criteria("Customer has said whether they need anything further") \
            .set_functions(["start_service_request", "end_call", "cancel_flow"]) \
            .set_valid_contexts(["triage"])

    def _setup_functions(self):
        """Define SWAIG functions for service request workflow."""

        @self.tool(
            name="start_service_request",
            fillers={"en-US": ["Let me pull up a new service request."]},
            description="Begin a new service request once the caller needs HVAC service."
        )
        def start_service_request(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            return (
                SwaigFunctionResult(
                    "I'll get a service request started for you. "
                    "Before I take your details - is this an emergency? "
                    "That means no heat in freezing conditions, no cooling in dangerous heat, "
                    "or you smell gas."
                )
                .swml_change_context("triage")
                .update_global_data({"pending_request": {}})
            )

        @self.tool(
            name="set_urgency",
            fillers={"en-US": ["Let me note the urgency."]},
            description=(
                "Record whether this is an emergency. Call as soon as the caller has "
                "indicated urgency. An emergency is no heat in freezing conditions, no "
                "cooling in dangerous heat, a gas smell, or anything unsafe."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "is_emergency": {
                        "type": "boolean",
                        "description": "True for an emergency, false for a routine service request."
                    },
                    "gas_smell": {
                        "type": "boolean",
                        "description": "True only if the caller reports smelling gas."
                    },
                    "confirmed_by_caller": {
                        "type": "boolean",
                        "description": (
                            "True ONLY if you asked the caller whether this is an "
                            "emergency and they answered. Your own read of the "
                            "problem is not confirmation. False if you are "
                            "inferring it from what they described."
                        )
                    },
                    # The caller has ALREADY described the problem by the time
                    # urgency is clear; banking it here stops the re-ask.
                    "issue_type": {
                        "type": "string",
                        "enum": ["ac_repair", "heating_repair"],
                        "description": (
                            "Which system, if the caller has already made it clear. "
                            "ac_repair for cooling, heating_repair for heat. Omit "
                            "ONLY if they genuinely have not said."
                        )
                    },
                    "issue_description": {
                        "type": "string",
                        "description": (
                            "The caller's own description of the problem, if they "
                            "have given one. Their words, not a summary. Omit if "
                            "they have not described it yet."
                        )
                    }
                },
                "required": ["is_emergency", "confirmed_by_caller"]
            }
        )
        def set_urgency(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            is_emergency = bool(args.get("is_emergency", False))
            gas_smell = bool(args.get("gas_smell", False))
            confirmed = bool(args.get("confirmed_by_caller", False))

            # An emergency pages the on-call technician overnight, so it is the
            # caller's call to make, not a guess from the problem description
            # ("my air conditioner is not working" became an emergency with
            # nobody asked). Enforced here because the prompt alone was skipped.
            # Gas is the exception: you do not ask someone who smells gas.
            if is_emergency and not confirmed and not gas_smell:
                return SwaigFunctionResult(
                    "Ask the caller directly before recording this. Say what you "
                    "think - that it sounds like something to send someone out "
                    "for tonight - and ask whether they want it treated as an "
                    "emergency, or whether it can wait for normal business "
                    "hours. Then call set_urgency again with their answer and "
                    "confirmed_by_caller set to true."
                )
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {}) or {}
            pending = global_data.get("pending_request", {}) or {}

            pending["is_emergency"] = is_emergency
            pending["gas_smell"] = gas_smell
            for key in ("issue_type", "issue_description"):
                val = (args.get(key) or "").strip()
                if val:
                    pending[key] = val
            global_data["pending_request"] = pending

            if gas_smell:
                response = (
                    "If you smell gas, please leave the building right now and call your "
                    "gas utility or nine one one from outside. I will still take your details "
                    "so a technician can follow up. "
                )
            elif is_emergency:
                response = (
                    "Understood, I'm treating this as an emergency and I'll page the on-call "
                    "technician as soon as I have your details. I'll keep this brief. "
                )
            else:
                response = "Thanks, I'll take the full details for a routine service visit. "
            # gather_info asks the first question on entry, so this only hands over.
            response += "Let me take a few details."

            target = "emergency_intake" if is_emergency else "service_request"
            return (
                SwaigFunctionResult(response)
                .swml_change_context(target)
                .update_global_data(global_data)
            )

        @self.tool(
            name="confirm_request",
            fillers={"en-US": ["Submitting your service request now."]},
            description="Finalize and submit the service request."
        )
        def confirm_request(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {}) or {}
            # gather_info writes the intake answers under its output_key;
            # set_urgency writes the routing decision to pending_request. A
            # field can legitimately arrive from either, intake first.
            intake = global_data.get("intake", {}) or {}
            pending = global_data.get("pending_request", {}) or {}

            def field(name, default=""):
                v = intake.get(name)
                if v in (None, ""):
                    v = pending.get(name)
                return default if v in (None, "") else v

            def richer(name, default=""):
                # The more informative of the two: triage heard "furnace isn't
                # working", the gather got "Not working", and the terse one won.
                a = str(intake.get(name) or "").strip()
                b = str(pending.get(name) or "").strip()
                return (a if len(a) >= len(b) else b) or default

            required = ["customer_name", "service_address", "issue_type",
                        "callback_primary", "issue_description"]
            missing = [f for f in required if not field(f)]

            # A gather answer can be confirmed and still be wrong: one call
            # filed the caller's NAME as the service address. Cheap shape
            # checks -- only reject what cannot possibly be an address.
            addr = normalize_spoken_digits(str(field("service_address")).strip())
            name = str(field("customer_name")).strip()
            if addr and addr.lower() == name.lower():
                missing.append("service_address (the name was recorded instead)")
            elif addr and not any(ch.isdigit() for ch in addr):
                missing.append("service_address (no street number)")

            if missing:
                return SwaigFunctionResult(
                    f"I'm missing some information: {', '.join(missing)}. Let me get those details."
                )

            # Gather returns free text, set_urgency the enum; match either.
            raw_type = str(field("issue_type")).lower()
            issue_type = "heating_repair" if ("heat" in raw_type or "furnace" in raw_type) \
                else "ac_repair"

            ticket_number = generate_ticket_number()
            ticket = {
                "id": ticket_number,
                "customer_name": field("customer_name"),
                "service_address": addr,
                "unit_info": field("unit_info"),
                "ownership": field("ownership", "unknown"),
                "callback_primary": field("callback_primary"),
                "callback_alternate": field("callback_alternate"),
                "issue_type": issue_type,
                "is_emergency": bool(pending.get("is_emergency", False)),
                "gas_smell": bool(pending.get("gas_smell", False)),
                "issue_description": richer("issue_description"),
                "created_at": datetime.utcnow().isoformat(),
                "status": "pending"
            }
            self.service_requests[ticket_number] = ticket

            global_data["pending_request"] = {}
            global_data["intake"] = {}
            global_data["last_request_id"] = ticket_number

            # No pager on the showcase (upstream SMSes TECH_PAGER_NUMBER); the
            # wording is upstream's for an unconfigured pager.
            urgency_msg = ("right away - the on-call technician is being notified now"
                           if ticket["is_emergency"] else "during our next available slot")

            spoken_number = say_digits(ticket_number)
            result = SwaigFunctionResult(
                f"Your service request is submitted. Read the ticket number to the caller "
                f"clearly and do not skip it: the number is {spoken_number}. "
                f"Say it a second time to be sure: {spoken_number}. "
                f"Then tell them dispatch will call back {urgency_msg}, "
                "and ask if there is anything else."
            )
            result.update_global_data(global_data)
            # Land in the closing context explicitly, or the model idles in
            # review and improvises at a caller who is trying to hang up.
            result.swml_change_context("greeting")
            # The hosted dispatch board (web/apps/afterhours/app.js) reads
            # eventData.request, as upstream has always sent it.
            result.swml_user_event({
                "type": "request_submitted",
                "request": ticket
            })
            return result

        @self.tool(
            name="end_call",
            fillers={"en-US": ["Thanks for calling."]},
            description=(
                "End the call. Use ONLY once the caller has what they need and "
                "has said they want nothing further. Say goodbye first - this "
                "hangs up immediately."
            ),
            parameters={"type": "object", "properties": {}}
        )
        def end_call(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            return SwaigFunctionResult(
                "Thanks for calling Wire Heating and Air. Someone will be in "
                "touch shortly. Take care."
            ).hangup()

        @self.tool(
            name="cancel_flow",
            fillers={"en-US": ["No problem, clearing that."]},
            description="Cancel the current action and return to the main menu."
        )
        def cancel_flow(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            return (
                SwaigFunctionResult(
                    "No problem. Is there anything else I can help you with?"
                )
                .swml_change_context("greeting")
                .update_global_data({"pending_request": {}})
            )
