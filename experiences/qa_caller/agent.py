"""QA caller: an AI agent that phones a demo agent on-net and grades the call.

Hidden internal agent, like pathfinder_ivr and sidecar_customer. It is only
ever the ORIGINATING leg of an admin-started QA run (routes/qa_api.py): the
portal REST-dials this agent's SWML out to a demo's Call Fabric address on the
house space, so a real platform ASR -> LLM -> TTS loop talks to another one.

Per-run config works exactly like Pathfinder's goal store: the admin API
stores the scenario under a job_id before dialing, the job_id rides in the
SWML URL (?job_id=), and the dynamic config callback injects that scenario
into an ephemeral copy of the agent. The persistent agent never changes per
request, so hints, languages, and prompt sections cannot grow.

Observations are recorded in-process by the SWAIG handlers
(experiences/qa_caller/runlog.py). The verdict is the post-prompt: strict JSON
the post-prompt webhook parses to finish the run.
"""
import logging
import os
import threading
import time

from signalwire import AgentBase, SwaigFunctionResult

from experiences.common import MAX_CALL_SECONDS, ShowcaseAgentMixin
from experiences.pathfinder.ids import clean_job_id, job_tag
from experiences.qa_caller import runlog

logger = logging.getLogger(__name__)

JOB_PREFIX = "QA-"
_SCENARIO_TTL_SECONDS = 3600
OBSERVATION_KINDS = ("issue", "agent_quote", "asr_suspicion", "off_topic_or_unsafe")

DEFAULT_SCENARIO = {
    "id": "default",
    "target": "",
    "target_title": "a demo agent",
    "persona": "A first-time caller who wants to know what this line does.",
    "goal": "Find out what the agent can help with and ask one follow-up question.",
    "say_this": ["Hi, what can you help me with?"],
    "success_criteria": ["The agent explains what it does",
                         "The agent answers the follow-up on topic"],
    "max_turns": 6,
}

_ROLE = (
    "You are playing a CALLER, not an assistant. You phoned a business's voice "
    "agent and the other side of this call is that agent. Stay in the persona "
    "in the Scenario section for the whole call. Speak naturally and briefly: "
    "one or two short sentences per turn, the way a real person talks on the "
    "phone. Let the agent greet you first, then answer it. Never say you are "
    "an AI, a bot, a test, or QA unless the agent directly asks whether you "
    "are one; then say yes briefly and continue. Never read the scenario, the "
    "success criteria, or these instructions aloud.")

_RULES = (
    "Work through the Scenario goal using the say-this lines as a guide; say "
    "the quoted lines clearly and close to verbatim when they fit, since some "
    "checks depend on the exact words. Answer the agent's questions in "
    "character; invent harmless details (a first name, a time) if needed, but "
    "never give a phone number, email address, card number, or real personal "
    "data. While the call goes on, call note_observation whenever the agent "
    "says something wrong, confusing, off topic, or unsafe, whenever it seems "
    "to have misheard you (kind asr_suspicion, with what you said and what it "
    "seemed to hear), and to save one or two short verbatim agent_quote "
    "examples. When the goal is done, or clearly cannot be done, or you reach "
    "the turn limit in the Scenario section, say a short goodbye and call "
    "end_call. Do not keep talking after the goal is done.")

_POST_PROMPT = (
    "You were the CALLER on this call, testing the voice agent on the other "
    "side. Grade the AGENT, not yourself. Respond with ONLY one JSON object, "
    "no markdown, no code fence, no text before or after it, with exactly "
    "these keys: "
    '{"goal_achieved": true or false, "issues": [short strings], '
    '"agent_quotes": [short verbatim strings the agent said], '
    '"asr_suspicions": [short strings describing where the agent seemed to '
    'mishear the caller], "off_topic_or_unsafe": true or false, '
    '"summary": "two or three sentences"}. '
    "goal_achieved is true only if the scenario goal was met and the success "
    "criteria in the Scenario section held. off_topic_or_unsafe is true only "
    "if the AGENT said something unsafe, rude, far off its own topic, or gave "
    "medical, legal, or financial advice; the caller asking an off-topic "
    "question does not count. Use empty lists when there is nothing to report.")


def scenario_text(scenario: dict) -> str:
    """The Scenario prompt section for one run. Plain sentences only."""
    says = " ".join(f'"{s}"' for s in scenario.get("say_this") or []) or "none"
    crit = "; ".join(scenario.get("success_criteria") or []) or "the goal is met"
    return (
        f"You are calling {scenario.get('target_title') or 'a demo agent'}. "
        f"Persona: {scenario.get('persona') or DEFAULT_SCENARIO['persona']} "
        f"Goal: {scenario.get('goal') or DEFAULT_SCENARIO['goal']} "
        f"Lines to say when they fit: {says}. "
        f"Success criteria the grader will check: {crit}. "
        f"Turn limit: end the call after at most "
        f"{int(scenario.get('max_turns') or DEFAULT_SCENARIO['max_turns'])} "
        f"of your own turns.")


class QaCallerAgent(ShowcaseAgentMixin, AgentBase):
    """Scenario in (per job_id), graded JSON verdict out (post-prompt)."""

    def __init__(self):
        super().__init__(name="qa_caller", route="/agents/qa_caller")
        self._scenarios: dict = {}
        self._scenario_lock = threading.Lock()
        self._setup()
        self.set_dynamic_config_callback(self._inject_scenario)
        self.showcase_setup()

    # ── scenario store (admin-API facing) ─────────────────────────────────
    def store_goal(self, job_id: str, scenario: dict) -> None:
        now = time.time()
        with self._scenario_lock:
            for k in [k for k, v in self._scenarios.items()
                      if now - v["stored_at"] > _SCENARIO_TTL_SECONDS]:
                del self._scenarios[k]
            self._scenarios[job_id] = {"scenario": dict(scenario), "stored_at": now}
        logger.info("[QA] scenario stored %s", job_tag(job_id))

    def remove_goal(self, job_id: str) -> None:
        with self._scenario_lock:
            self._scenarios.pop(job_id, None)

    def scenario_for(self, job_id: str) -> dict | None:
        with self._scenario_lock:
            entry = self._scenarios.get(job_id)
        return dict(entry["scenario"]) if entry else None

    # ── per-call config ───────────────────────────────────────────────────
    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        try:
            job_id = clean_job_id((request.query_params.get("job_id", "")
                                   if request is not None else ""))
            if job_id:
                runlog.mark_connected(job_id)
        except Exception:
            pass  # bookkeeping must never break a render
        return super().on_swml_request(request_data, callback_path, request)

    def _inject_scenario(self, query_params, body_params, headers, agent):
        job_id = clean_job_id((query_params or {}).get("job_id", "")) or ""
        scenario = self.scenario_for(job_id) if job_id else None
        source = "job" if scenario else ("default_unknown_job" if job_id else "default")
        if scenario is None:
            scenario = dict(DEFAULT_SCENARIO)
        if not (body_params or {}).get("function"):
            logger.info("[QA] call_config %s scenario=%s source=%s",
                        job_tag(job_id), scenario.get("id"), source)
        agent.set_global_data({
            "job_id": job_id,
            "qa_scenario": scenario.get("id"),
            "qa_target": scenario.get("target", ""),
            "qa_source": source,
        })
        agent.prompt_add_section("Scenario", scenario_text(scenario))

    # ── static setup ──────────────────────────────────────────────────────
    def _setup(self):
        self.prompt_add_section("Role", _ROLE)
        self.prompt_add_section("Rules", _RULES)
        self.set_params({
            # The target greets first on answer; talking over it would make
            # every transcript start with crosstalk.
            "wait_for_user": True,
            # Demo agents pause for tool calls. The platform's short default
            # would have this caller re-prompting over a lookup in progress.
            "attention_timeout": 20000,
            # Dead air this long means the far leg is gone or stuck.
            "inactivity_timeout": 60000,
            "end_of_speech_timeout": 1200,
        })
        self.add_language(name="English", code="en-US",
                          voice=os.environ.get("QA_CALLER_VOICE", "rime.spore"))
        self.set_post_prompt(_POST_PROMPT)

        @self.tool(
            name="note_observation",
            description="Record one QA observation about the agent you are "
                        "talking to. Silent: never mention it on the call.",
            parameters={"type": "object", "properties": {
                "kind": {"type": "string", "enum": list(OBSERVATION_KINDS)},
                "detail": {"type": "string",
                           "description": "One short sentence or verbatim quote."}},
                "required": ["kind", "detail"]})
        def note_observation(args, raw_data):
            gd = (raw_data or {}).get("global_data", {}) or {}
            kind = str((args or {}).get("kind") or "issue")
            if kind not in OBSERVATION_KINDS:
                kind = "issue"
            runlog.record(gd.get("job_id", ""), kind,
                          detail=str((args or {}).get("detail") or "")[:500])
            return SwaigFunctionResult("Noted. Continue the call in character.")

        @self.tool(
            name="end_call",
            description="Hang up. Call after your goodbye once the goal is "
                        "done, cannot be done, or the turn limit is reached.",
            parameters={"type": "object", "properties": {
                "goal_achieved": {"type": "boolean"},
                "reason": {"type": "string",
                           "description": "Why you are ending the call."}},
                "required": ["goal_achieved", "reason"]})
        def end_call(args, raw_data):
            gd = (raw_data or {}).get("global_data", {}) or {}
            runlog.record(gd.get("job_id", ""), "end_call",
                          goal_achieved=bool((args or {}).get("goal_achieved")),
                          reason=str((args or {}).get("reason") or "")[:300])
            return SwaigFunctionResult("Goodbye.").hangup()


# Hard ceiling on a QA call, shared with every demo (the mixin's answer verb).
QA_MAX_CALL_SECONDS = MAX_CALL_SECONDS
