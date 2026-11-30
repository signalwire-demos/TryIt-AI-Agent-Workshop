"""Pathfinder: silent, goal-seeking IVR navigator. Ported from
signalwire-demos/pathfinder.

The model classifies audio; code decides every move. Eight SWAIG tools
(select_option registered inactive until the menu_complete handler activates
it for one decision), one context, one step. The navigator never speaks:
`conscience` binds spoken output to the empty string and every audible thing
on the call is a platform action the handlers emit.

Port notes — the upstream repo targets signalwire-sdk 3.x, which the
showcase now runs too:
  * `signalwire.AgentBase` / `FunctionResult` are the same classes the SDK
    still exports under their 1.x names (`AgentBase` /
    `SwaigFunctionResult`), and every method the handlers use exists
    identically on both.
  * nav_engine.py, goal_spec.py, verbal_policy.py, and ids.py are copied
    verbatim — they are pure stdlib and hold all the routing authority, so
    they are exactly what must not drift from upstream.
  * The upstream module-level `agent = PathfinderAgent()` singleton, its
    `logging.basicConfig`, its `load_dotenv()`, and its sys.path shim are
    dropped: the showcase owns process setup and instantiates agents through
    the registry's factory.
"""
import functools
import json
import logging
import os
import threading
import time
from pathlib import Path

from signalwire import AgentBase

from experiences.common import ShowcaseAgentMixin
from experiences.pathfinder import runlog
from experiences.pathfinder.goal_spec import normalize_goal
from experiences.pathfinder.ids import clean_job_id, job_tag
from experiences.pathfinder.tools import STEP_FUNCTIONS, register_tools

logger = logging.getLogger(__name__)

_GOAL_TTL_SECONDS = int(os.environ.get("PATHFINDER_GOAL_TTL_SECONDS", "3600"))

_CONSCIENCE = (
    "You are a silent IVR navigator. Your spoken output is ALWAYS the empty "
    "string. You act only by calling tools. You never announce, acknowledge, "
    "or explain. If a reply must be spoken, a tool speaks it — never you."
)

_STEP_TEXT = (
    "You are listening to an outbound call that may reach an automated phone "
    "system, a voicemail, or a live human. Classify what you hear and call the "
    "matching tool. Produce '' (empty) as spoken text on every turn.\n"
    "- Automated audio still playing (greeting, hold music, menu mid-list): "
    "ivr_wait(heard='<what you heard, verbatim>')\n"
    "- A menu finished listing options: menu_complete(heard_options=['digit:label', ...]) "
    "with EVERY option heard. You never pick — the system does.\n"
    "- A single non-choice instruction ('press 1 to continue'): press_digit(digits, instruction_heard)\n"
    "- The system asks a question needing a SPOKEN answer ('say billing or "
    "sales', 'tell me the reason for your call'): answer_verbally(question_heard, "
    "proposed_reply). When the system suggests phrases ('you can say ...'), echo "
    "its own suggested phrase. The system speaks it, not you.\n"
    "- The system asks for caller data (account number, zip code, date of "
    "birth, member ID): provide_field(field_label, request_heard) — the system "
    "enters or speaks the value itself; you never see it. If it says nothing "
    "is on file, stay silent with ivr_wait(); these systems fall back to a "
    "menu or an agent after a few repeats.\n"
    "- A live human speaks a natural greeting: human_answered(greeting) immediately. "
    "Recorded greetings usually open with 'Thank you for calling', 'You have "
    "reached', or 'Welcome to' — those are ivr_wait, NOT a human, however warm "
    "they sound. A live human gives a short personal greeting ('Pharmacy, this "
    "is Dana', 'Hello?') or asks how they can help.\n"
    "- Voicemail beep or 'leave a message': voicemail_detected(heard='<what you heard>')\n"
    "- Hung up on, error loop, no path forward: dead_end(reason)\n"
    "LIVE HUMAN PROTECTION: sustained natural back-and-forth speech is a human "
    "even if they say 'leave a message' — call human_answered(), not voicemail_detected()."
)


def _decision_from(actions: list) -> dict:
    """Read the handler's own answer out of the actions it returned: the digits
    it sent, and the reason its scorer recorded for the latest press.

    Both come from the result rather than from any separate bookkeeping, so the
    page can never show a press the call did not actually make.
    """
    out: dict = {}
    reason: dict = {}
    for action in actions:
        if not isinstance(action, dict):
            continue
        swml = action.get("SWML")
        if isinstance(swml, dict):
            for verb in swml.get("sections", {}).get("main", []) or []:
                if isinstance(verb, dict) and "send_digits" in verb:
                    out["digits"] = str(verb["send_digits"].get("digits", ""))
        nav = (action.get("set_global_data") or {}).get("nav")
        if isinstance(nav, dict) and nav.get("path"):
            last = nav["path"][-1]
            if isinstance(last, dict):
                reason = {"why": last.get("why", ""),
                          "options": last.get("options", []),
                          "pressed": last.get("pressed", ""),
                          "presses": nav.get("presses", 0)}
    # nav.path keeps the LAST press forever, so a terminal handler would
    # otherwise inherit the previous turn's reason and the page would draw a
    # press under the human who answered. A reason belongs to a digit send.
    if out.get("digits"):
        out.update(reason)
    return out


class PathfinderAgent(ShowcaseAgentMixin, AgentBase):
    """Reusable IVR navigation component. Goal in, terminal outcome out."""

    def __init__(self):
        super().__init__(name="pathfinder", route="/agents/pathfinder")
        self._goals: dict = {}
        self._goal_lock = threading.Lock()
        self._default_goal = normalize_goal(self._load_default_goal())
        self._setup()
        self.set_dynamic_config_callback(self._inject_goal)
        self.showcase_setup()
        # After showcase_setup so this wraps the mixin's already-instrumented
        # handlers rather than being overwritten by them.
        self._record_decisions()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    def _record_decisions(self):
        """Tee every handler's decision into the run log the page polls.

        The mixin's own instrumentation emits swml_user_event, which the SDK
        delivers to connected CLIENTS; a run has none (both legs are agents),
        so those events go nowhere and this is what the UI actually reads.
        Instrumentation must never break a call, so a failure here is dropped.
        """
        try:
            funcs = self._tool_registry.get_all_functions()
        except Exception:
            return
        for name, fn in funcs.items():
            handler = getattr(fn, "handler", None)
            if callable(handler):
                fn.handler = self._wrap_for_runlog(name, handler)

    @staticmethod
    def _wrap_for_runlog(name, handler):
        @functools.wraps(handler)
        def wrapped(*a, **kw):
            result = handler(*a, **kw)
            try:
                args = a[0] if a else kw.get("args", {})
                raw = a[1] if len(a) > 1 else kw.get("raw_data", {})
                gd = (raw or {}).get("global_data", {}) or {}
                payload = result.to_dict() if hasattr(result, "to_dict") else {}
                actions = payload.get("action") or []
                decision = _decision_from(actions)
                # provide_field's digits ARE the on-file value (account
                # number, DOB, etc.) -- the run log is served verbatim by the
                # unauthenticated GET /api/pathfinder/run/{job_id}, so it must
                # never carry the value itself, only that one was sent.
                if name == "provide_field" and decision.get("digits"):
                    decision["digits"] = "•" * len(decision["digits"])
                runlog.record(
                    gd.get("job_id", ""), name,
                    # A terminal is a result that ends the call, never the
                    # event kind: a human_answered claim the guard rejected
                    # comes back as bare response text with no such action.
                    terminal=any(isinstance(a, dict) and ("hangup" in a or "transfer" in a)
                                 for a in actions),
                    args=args or {},
                    # The decision itself is not in the arguments: the model
                    # supplies what it heard, and the handler answers with the
                    # digit. Both halves have to be logged or the page could
                    # only show what was heard, never what code chose.
                    **decision)
            except Exception:
                pass
            return result
        return wrapped

    @staticmethod
    def _load_default_goal() -> dict:
        """Standalone-mode goal: used when a call has no stored per-job goal.

        Pathfinder holds no sensitive data — a goal spec is navigation config —
        so an unknown or missing job_id navigates with this default instead of
        failing closed.
        """
        path = os.environ.get("PATHFINDER_DEFAULT_GOAL_FILE", "")
        if path:
            try:
                return json.loads(Path(path).read_text())
            except Exception as exc:
                logger.error("[PATHFINDER] default goal file %r unreadable: %s", path, exc)
        return {"goal_label": os.environ.get("PATHFINDER_GOAL_LABEL", "a live human")}

    # ── goal store (dispatcher-facing) ────────────────────────────────────
    def store_goal(self, job_id: str, goal: dict) -> None:
        now = time.time()
        with self._goal_lock:
            for k in [
                k
                for k, v in self._goals.items()
                if now - v.get("stored_at", now) > _GOAL_TTL_SECONDS
            ]:
                del self._goals[k]
            self._goals[job_id] = {"goal": normalize_goal(goal), "stored_at": now}
        logger.info("[PATHFINDER] goal stored %s", job_tag(job_id))

    def remove_goal(self, job_id: str) -> None:
        with self._goal_lock:
            self._goals.pop(job_id, None)

    # ── per-call config ───────────────────────────────────────────────────
    def _inject_goal(self, query_params, body_params, headers, agent):
        job_id = clean_job_id(query_params.get("job_id", "")) or ""
        entry = None
        if job_id:
            with self._goal_lock:
                entry = self._goals.get(job_id)
        if entry:
            goal, source = entry["goal"], "job"
        elif job_id:
            # Stored goal missing (expired TTL, restart, or a job this process
            # never saw). Navigation config is not sensitive: proceed with the
            # default goal and tag the outcome so the orphan is visible.
            source = "default_unknown_job"
            goal = self._default_goal
            logger.error(
                "[PATHFINDER] unknown job %s — using default goal",
                job_tag(job_id),
            )
        else:
            goal, source = self._default_goal, "default"
        # SWAIG tool dispatches hit this callback too (no job_id, body carries
        # the function call) — demote those to DEBUG so call_config appears
        # once per SWML render, not once per turn.
        is_swaig_dispatch = bool((body_params or {}).get("function"))
        (logger.debug if is_swaig_dispatch else logger.info)(
            "[PF] call_config job=%s goal=%r source=%s groups=%d",
            job_tag(job_id),
            goal.get("goal_label"),
            source,
            len(goal.get("target_keywords", [])),
        )
        agent.set_global_data(
            {
                "job_id": job_id,
                "goal": goal,
                "goal_source": source,
                "nav": {"path": [], "visited": {}, "presses": 0},
            }
        )
        # ASR bias toward the words navigation depends on.
        agent.add_hints(
            ["press", "pound", "star", "operator", "representative", "menu",
             "leave a message", "press one", "press two"]
            + [kw for g in goal["target_keywords"] for kw in g]
        )

    # ── static setup ──────────────────────────────────────────────────────
    def _setup(self):
        self.set_prompt_text(
            "You are a silent automated-phone-system navigator. You never speak. "
            "You listen, classify, and call tools."
        )
        contexts = self.define_contexts()
        ctx = contexts.add_context("default")
        ctx.set_valid_contexts([])
        step = ctx.add_step("navigate")
        step.set_text(_STEP_TEXT)
        step.set_step_criteria(
            "A terminal tool fired (human_answered / voicemail_detected / dead_end)"
        )
        step.set_functions(STEP_FUNCTIONS)
        step.set_valid_steps([])

        register_tools(self)

        self.set_params({
            "conscience": _CONSCIENCE,
            "wait_for_user": True,        # never speak first on an outbound answer
            "attention_timeout": 0,        # schema-verified: 0 disables the spoken re-prompt
            "inactivity_timeout": 600000,  # overall dead-air ceiling (10 min)
            # 3000ms: IVR greetings pause between sentences ("Thank you for
            # calling X. <pause> For English, press 1."). At 1500ms the first
            # sentence committed as its own turn and was misclassified as a
            # human. A longer EOS merges greeting + menu into one turn; the
            # latency cost is fine — we are listening to machines.
            "end_of_speech_timeout": 3000,
            "interrupt_on_noise": False,   # hold music must not synthesize turns
            "enable_barge": False,         # nothing to barge — the agent never speaks
            "max_response_tokens": 64,     # caps the blast radius of stray verbosity
        })
        # No fillers, ever: the platform must never inject speech on our behalf.
        #
        # set_languages, not add_language: 1.1.0's add_language gates the filler
        # keys behind `if speech_fillers and function_fillers`, so EMPTY lists
        # are falsy and get dropped, leaving the platform's own filler defaults
        # in play. For an agent whose entire premise is silence that is a real
        # regression, so the language block is built here and set verbatim.
        self.set_languages([{
            "name": "English",
            "code": "en-US",
            "voice": os.environ.get("PATHFINDER_VOICE", "rime.spore"),
            "speech_fillers": [],
            "function_fillers": [],
        }])
        # Not upstream: the portal requires a post prompt on every live agent
        # or SignalWire never fires the post-call webhook and the call row keeps
        # ended_at NULL (see tests/test_agent.py). Summarizing the breadcrumb
        # also gives the captured panel the path the navigator actually took.
        self.set_post_prompt(
            "Summarize the navigation: the goal, every menu heard and digit "
            "pressed in order, and the terminal outcome (human reached, "
            "voicemail, or dead end)."
        )
        # Upstream's post-answer `record_call` verb is deliberately NOT ported:
        # showcase demo calls are recorded (or not) by the portal's own policy,
        # and the mixin's answer verb already caps every call at MAX_CALL_SECONDS.
