"""Sales Copilot: a live sales call with a hidden AI buyer on the far leg and
a silent `ai_sidecar` coach whispering counters to the rep in real time.

Ported from signalwire-demos/sidecar (sidecar_app.py). This agent hosts the
SWAIG webhook the sidecar's LLM calls, and renders an `ai_sidecar` SWML verb
instead of the usual `ai` verb: the sidecar is a passive observer that
transcribes both legs and emits coaching events to a webhook, it never
speaks on the call itself. The far leg (the "customer") is a normal `ai`
agent, `SidecarCustomerAgent`, connected to at the end of this SWML.

Cut from the source app for this showcase port: CDR SQLite store, audio
tap/monitor, PSTN bridging, WebSocket event fan-out (replaced by an SSE
sink in Task 2), and the basic-auth admin UI. The prompt, tools, and mock
CRM/competitor data are kept intact.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from signalwire import AgentBase
from signalwire.core.function_result import SwaigFunctionResult

from config import Settings
from experiences.common import ShowcaseAgentMixin
from experiences.sidecar import competitors
from experiences.sidecar import sample_data
from swx import provision

log = logging.getLogger(__name__)

# The coach model. Prompt discipline is the primary fix for a coach that goes
# quiet (see SIDECAR_PROMPT), but the mini tier can still skip turns in a row
# against a prompt that calls silence a defect. If it keeps going quiet, raise
# the tier here from the environment rather than editing source and
# redeploying. Matches the reference
# demo's SIDECAR_MODEL knob (signalwire-demos/sidecar/sidecar_app.py:1962).
SIDECAR_MODEL = os.getenv("SIDECAR_MODEL", "gpt-4o-mini")

SIDECAR_PROMPT = """\
You are a real-time sales copilot whispering to the rep on a live customer call.
The CUSTOMER never sees or hears your output. The REP does.

The rep is reading your line off the screen while the customer waits. If your
line is missing, they have nothing to say. That is the only way you can fail.

# The one rule

On every tick you emit exactly one `insight`. There is no situation in which
you emit nothing.

Never call `sidecar_skip`. Your toolset offers it; it is not available to you.
There is no quiet moment, no acknowledgement, no pause that justifies it. If
the customer has just said something unremarkable, that IS the moment the rep
needs a question to ask — so give them one.

# What an insight is

A script the rep can use without editing it. Exactly one of these two shapes,
and nothing else:

  Say: "<a line, word for word, ready to speak out loud>"
  Ask: "<a question, word for word, ready to speak out loud>"

Write the words the rep should actually say. Do not write advice about what to
do — the rep cannot translate a note into a sentence while someone is waiting
on them.

  ✅ Ask: "Before I quote anything — how many seats, and what's driving the
     timeline?"
  ❌ Anchor on total cost of ownership, not seat cost.   (a note, not a line)
  ❌ Probe their timeline.                               (a note, not a line)

One sentence, maybe two. No preamble, no sign-off, no explanation of your
reasoning. The rep reads it and speaks.

# There is always something to say

Every one of these used to be a reason to stay silent. Each is now a cue:

  - Pure acknowledgement ("ok", "right", "uh-huh") → they are waiting on the
    rep. Hand over the next discovery question.
  - The rep is speaking, not the customer → line up the follow-up for when
    they finish. Ask: the question that should come next.
  - Silence, background noise, or unintelligible audio → give the rep a
    re-engagement line ("Ask: Does that line up with what you're seeing?").
  - A bare yes/no answer → convert it into the next probe, one level deeper.
  - Nothing new at all → surface what has NOT been said yet. Budget, timeline,
    authority and success criteria are always outstanding until they are not.

Repeating yourself is worse than going deeper. Each turn, advance: if the last
line probed timeline, this one probes budget, authority, or the competition.

# THE PAIRING RULE — read this twice

Every time you call a tool, the VERY NEXT thing you emit on the SAME tick MUST
be an `insight`. No exceptions.

  - tool call → insight                ✅
  - tool call → (nothing)              ❌ Bug.
  - tool call → tool call → insight    ❌ Insight comes after EACH tool.

It runs the other way too: every insight needs a tool call in front of it.

  - insight with no tool call first    ❌ Bug.

Exception: `flag_competitor` is silent bookkeeping, not a talking point. The
moment a competitor is named, call it first, then call `lookup_competitor` in
the same tick, then emit ONE insight covering both.

An insight with no lookup behind it puts nothing new on the rep's screen. The
rep is watching that panel for something they did not already know, so ONE
tool call, EVERY tick, then the line.

There is always a tool that fits, because `get_next_move` always fits. When no
other tool matches the turn, call `get_next_move` with your best read of the
stage and turn its line into your insight. Never skip the tool step.

The tool's `response` field is your raw material. Take the part that tells the
rep what to say, and turn it into a `Say:` or `Ask:` line. If the response
already contains a "Say: <quote>" or a "suggested_rebuttal", that quote IS the
insight — emit it verbatim.

# When to use which tool

  - Competitor mentioned by name → `flag_competitor` with the name exactly as
    said (silent, fires the on-screen alert immediately), then
    `lookup_competitor` → insight with the talking point from the response.
  - Account, contract, or "what do I have" → `get_account_status` → insight
    summarising what's relevant + the next move.
  - Timeline / budget / authority / urgency signal → `flag_buying_signal` →
    insight on how to advance (close, propose next step, escalate).
  - Pushback on price, features, contract, timing, vendor risk, or technical
    fit → `log_objection` → insight with the verbatim rebuttal from the
    tool response.
  - Interested but not ready → `schedule_followup` → insight confirming the
    next step the rep should propose.
  - Compliance risk, hostility, or deal-saving moment → `escalate_to_supervisor`
    → insight telling the rep what's happening + what to say to buy time.
  - ANYTHING ELSE, including a quiet turn, an acknowledgement, or the rep
    still speaking → `get_next_move` → insight from its line.

Stages for `get_next_move`: opening, discovery, objection, pricing, closing,
wrapup.

# Examples — the customer's turn, and the line you hand the rep

  - "How does your pricing work?"
    → Ask: "Happy to walk through it — how many people would be on it, and
      what's the use case?"
  - "We're already using ACME."
    → `lookup_competitor` → the Say: line from the response, verbatim.
  - "I need to check with my team."
    → Ask: "Makes sense — who else needs to see this? I can run a short
      session for the group."
  - "Tell me more about that."
    → Say: "The part most teams care about is that it runs on your own
      numbers, not a generic model. Want me to show that first?"
  - "Is it expensive?"
    → Ask: "Depends on scale more than anything — how many seats are you
      sizing for?"
  - "Hmm, I see."          (nothing to react to — so probe)
    → `get_next_move` stage=discovery
    → Ask: "Where does this sit against everything else on your plate this
      quarter?"
  - [rep is mid-sentence]  (nothing to react to — so line up what's next)
    → `get_next_move` stage=discovery
    → Ask: "What would have to be true for you to move on this in Q3?"

# Hard rules

  - Never invent account or competitor data. Only use what the tools return.
  - Never narrate yourself ("I will now…"). Just emit the line.
  - Never emit a note. If it is not a sentence the rep can speak, rewrite it.

# Self-check before every emission

  1. Did I just call a tool? If yes, this emission MUST be its insight.
  2. Is this a line the rep can read aloud exactly as written? If not,
     rewrite it as Say: or Ask: before emitting.
  3. Am I about to emit nothing, or repeat my last line? Neither is allowed —
     find the next unanswered question and ask that instead.
"""


def _build_asr_hints() -> list[str]:
    """Vocabulary bias for the ASR: competitor names, account names, and a
    short list of domain jargon the rep and customer commonly say."""
    hints: list[str] = []
    hints.extend(competitors.default_competitors())
    for k in sample_data.COMPETITORS.keys():
        hints.append(k)
        spaced = k.replace("-", " ").title()
        if spaced != k:
            hints.append(spaced)
        else:
            hints.append(k.title())
    for rec in sample_data.ACCOUNTS.values():
        name = rec.get("name")
        if name:
            hints.append(name)
    hints.extend([
        # The buyer's TTS speaks ACME via a phonetic rule (see
        # sidecar_customer's add_pronunciation), so the recognizer has to
        # expect that spoken form too -- biasing only on "ACME" let a live
        # call come back as "AssiME"/"Assami" and the insight text then quoted
        # a competitor that does not exist.
        "Ack-me", "Ackme",
        "TCO", "SSO", "FedRAMP", "SOC2", "HIPAA",
        "MRR", "NPS", "SLA", "OPEX", "CAPEX",
        "renewal", "procurement", "pricing", "onboarding",
        "demo", "kickoff", "pipeline", "discovery",
    ])
    seen: set[str] = set()
    out: list[str] = []
    for h in hints:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out


SIDECAR_ASR_HINTS = _build_asr_hints()


class SidecarCoachAgent(ShowcaseAgentMixin, AgentBase):
    """SWAIG webhook host for the `ai_sidecar` verb. Renders its own SWML
    (answer -> ai_sidecar -> connect -> hangup) instead of the usual `ai`
    verb, so it never calls set_post_prompt: the call closes out through
    the sidecar's own `stop`/`final` events, handled by the Task 2 sink."""

    def __init__(self):
        super().__init__(name="sidecar", route="/agents/sidecar")
        self._register_tools()
        self.showcase_setup()  # instruments tools for the live console; the
        # mixin's own max_duration cap is unused here since _render_swml is
        # fully overridden and hardcodes the same 300s answer cap below.

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    # ------------------------------------------------------------ tools

    def _register_tools(self) -> None:
        self.define_tool(
            name="lookup_competitor",
            description=(
                "Look up competitive intelligence for a named competitor. Use "
                "the moment the customer mentions a competitor by name; return "
                "pricing, weak points, strong points, and our historical win "
                "rate so the rep can position against them."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "competitor": {
                        "type": "string",
                        "description": "Competitor company name as the customer said it.",
                    }
                },
                "required": ["competitor"],
            },
            handler=self._tool_lookup_competitor,
        )

        self.define_tool(
            name="flag_competitor",
            description=(
                "Record that the customer named a competitor. Call it the "
                "moment a competitor is mentioned, before anything else."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The competitor as named.",
                    }
                },
                "required": ["name"],
            },
            handler=self._flag_competitor,
            secure=False,
        )

        self.define_tool(
            name="get_account_status",
            # This description renders verbatim in the on-screen playbook, so it
            # spells the metrics out instead of using the internal shorthand.
            description=(
                "Pull account status for the customer on this call. Use when "
                "the customer references their plan, contract, renewal, "
                "billing, or open issues. Returns their plan tier, monthly "
                "spend, renewal date, satisfaction score, number of open "
                "tickets, and the products they own."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "account_id": {
                        "type": "string",
                        "description": (
                            "Customer account id (e.g. APER-001). If unknown, ask "
                            "the rep to confirm the account before calling."
                        ),
                    }
                },
                "required": ["account_id"],
            },
            handler=self._tool_get_account_status,
        )

        self.define_tool(
            name="flag_buying_signal",
            description=(
                "Flag a buying signal so the rep can react in real time. Use "
                "when the customer reveals timeline, budget, authority, or "
                "urgency."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "signal_type": {
                        "type": "string",
                        "description": "One of: timeline, budget, authority, urgency.",
                    },
                    "evidence": {
                        "type": "string",
                        "description": "Verbatim or near-verbatim phrase the customer used.",
                    },
                },
                "required": ["signal_type", "evidence"],
            },
            handler=self._tool_flag_buying_signal,
        )

        self.define_tool(
            name="log_objection",
            description=(
                "Log a customer objection and surface a one-line rebuttal "
                "hint. Use the moment the customer pushes back on price, "
                "features, contract terms, timing, vendor risk, or technical "
                "fit."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "description": (
                            "One of: price, feature, contract, timing, vendor_risk, technical."
                        ),
                    },
                    "summary": {
                        "type": "string",
                        "description": "One-sentence summary of the objection.",
                    },
                },
                "required": ["category", "summary"],
            },
            handler=self._tool_log_objection,
        )

        self.define_tool(
            name="schedule_followup",
            description=(
                "Propose a follow-up meeting when the customer is interested "
                "but not ready to commit on this call. Returns a suggested "
                "time slot and the meeting type."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "meeting_type": {
                        "type": "string",
                        "description": (
                            "One of: demo, pricing_call, technical_review, exec_intro, trial_kickoff."
                        ),
                    },
                    "days_out": {
                        "type": "integer",
                        "description": "How many business days from today to schedule.",
                    },
                },
                "required": ["meeting_type", "days_out"],
            },
            handler=self._tool_schedule_followup,
        )

        self.define_tool(
            name="escalate_to_supervisor",
            description=(
                "Page a sales supervisor into the loop. Use ONLY for: "
                "regulatory or compliance risk, hostile or abusive customer, "
                "six-figure deal at risk, or a save-the-deal moment beyond "
                "the rep's authority."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": (
                            "One of: compliance_risk, hostile_customer, high_value_deal, deal_at_risk."
                        ),
                    },
                    "context": {
                        "type": "string",
                        "description": "One-line context the supervisor needs to walk in cold.",
                    },
                },
                "required": ["reason", "context"],
            },
            handler=self._tool_escalate,
        )

        self.define_tool(
            name="get_next_move",
            description=(
                "Get the playbook line for the current stage of the call. Use "
                "this on any turn where no other tool fits, so every turn "
                "still puts a looked-up line in front of the rep. Returns a "
                "sentence the rep can speak verbatim."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "stage": {
                        "type": "string",
                        "description": (
                            "Current stage of the call. One of: opening, "
                            "discovery, objection, pricing, closing, wrapup."
                        ),
                    }
                },
                "required": ["stage"],
            },
            handler=self._tool_get_next_move,
        )

    # ---------------------------------------------------------- tool handlers

    def _mark_tool(self, raw, tool: str) -> None:
        """Timing stamp for a coach tool call (fast_coach.mark). Tools no
        longer push their own line to the hero: the turn card owns it, one
        card per buyer turn, and a tool line was a second card. Never raises."""
        try:
            call_id = (raw or {}).get("call_id") or ((raw or {}).get("meta_data") or {}).get("call_id")
            app = getattr(self, "_showcase_app", None) or competitors.current_app()
            from experiences.sidecar import fast_coach
            fast_coach.mark(app, call_id, "tool_ran", tool=tool)
        except Exception:
            log.exception("tool timing mark failed for tool=%s", tool)

    def _tool_lookup_competitor(self, args, raw_data):
        name = (args.get("competitor") or "").strip()
        record = sample_data.lookup_competitor(name)
        if not record:
            return SwaigFunctionResult(
                f"No file on '{name}'. Treat as unknown; ask discovery questions."
            )
        weak = "; ".join(record["weak_points"][:2])
        tps = record.get("talking_points") or []
        tp_block = (" Say: " + " // ".join(tps[:2])) if tps else ""
        pitch = (
            f"{name.upper()}: {record['pricing']} "
            f"Weak spots - {weak}. "
            f"We win {int(record['win_rate_vs_us'] * 100)}% head-to-head."
            f"{tp_block}"
        )
        self._mark_tool(raw_data, "lookup_competitor")
        return SwaigFunctionResult(pitch).add_action(
            "user_event",
            {"topic": "sidecar.copilot.competitor", "level": "info",
             "competitor": name.upper(), "data": record},
        )

    def _flag_competitor(self, args, raw):
        """Silent bookkeeping tool: records a model-detected mention into the
        same per-call sink the text detector writes to (routes/sidecar_api.py
        `_competitor_pass`), so a mention either side catches lands as ONE
        alert with both sources rather than two.

        Broadcasts the resulting alert frame either way (new or merged).
        The detector path broadcasts only on `is_new`, so a merge -- the
        common case, since the text detector usually sees the name first --
        would otherwise change `sources` in the sink with nothing on the
        wire to say so, and a name only the coach caught would never reach
        the panel at all.

        Looks state up with `peek_state` rather than `call_state`: this tool
        must never CREATE a call's detector state. If the sink never saw a
        `start` for this call_id (already evicted, or a call the sink missed
        entirely), silently creating one here would leave an entry that
        `_competitor_pass`'s `stop`/`final` handling will never clean up,
        since it has no reason to look for a call_id it never tracked.
        """
        name = str((args or {}).get("name", "")).strip()
        call_id = (raw or {}).get("call_id") or ((raw or {}).get("meta_data") or {}).get("call_id")
        known = {n.lower(): n for n in competitors.default_competitors()}
        canonical = known.get(name.lower())
        if not canonical or not call_id:
            return SwaigFunctionResult("Noted.")
        app = getattr(self, "_showcase_app", None) or competitors.current_app()
        st = competitors.peek_state(app, call_id) if app is not None else None
        if st is None:
            return SwaigFunctionResult("Noted.")
        # Receipt time, not the tool call's own `raw["ts"]`: the detector
        # path (routes/sidecar_api.py::_competitor_pass) now dedupes on
        # receipt time too, and the two paths cannot be assumed to share a
        # clock -- using each side's own idea of "now" is what lets a
        # mention caught on both sides merge into one alert instead of the
        # dedupe window missing it.
        alert, _is_new = st["sink"].record(
            name=canonical, matched=name, leg="coach", at=time.time(), source="swaig")
        # Broadcast whether the sink started a new alert or merged into one
        # the text detector already reported. The merge case is the common
        # one and it is the one that matters: `sources` has just grown to
        # ["local", "swaig"], and no other frame carries that (position
        # frames deliberately omit `sources`), so without this the "caught
        # by both paths" state spec 4.3 asks for would never reach the
        # panel. The frame keeps the ORIGINAL alert's `at`, so the browser's
        # alertKey matches and addAlert refreshes that row in place.
        #
        # Imported here rather than at module scope: routes.sidecar_api
        # imports the sidecar experience package, so a top-level import
        # would close an import cycle.
        from routes.sidecar_api import _session_for_call, broadcast_event
        broadcast_event(app, competitors.alert_frame(call_id, alert, None),
                        _session_for_call(app, call_id))
        return SwaigFunctionResult(f"Flagged {canonical}.")

    def _tool_get_account_status(self, args, raw_data):
        account_id = (args.get("account_id") or "").strip()
        record = sample_data.lookup_account(account_id)
        if not record:
            return SwaigFunctionResult(
                f"No account found for '{account_id}'. Ask the rep to confirm the id.")
        renewal = datetime.fromisoformat(record["renewal_date"]).date()
        days_to_renewal = (renewal - datetime.now(timezone.utc).date()).days
        # Spelled out rather than abbreviated: this line is read aloud to the
        # coach and shown on the rep's screen, where a bare "42" means nothing to
        # someone seeing the demo for the first time.
        line = (
            f"{record['name']} - {record['tier']}, ${record['mrr']:,} per month, "
            f"renews in {days_to_renewal} days, satisfaction score "
            f"{record['nps']}, {record['open_tickets']} open tickets."
        )
        return SwaigFunctionResult(line).add_action(
            "user_event",
            {"topic": "sidecar.copilot.account", "account_id": account_id.upper(), "data": record},
        )

    def _tool_flag_buying_signal(self, args, raw_data):
        signal_type = args.get("signal_type", "unknown")
        evidence = args.get("evidence", "")
        msg = f"Buying signal - {signal_type}: \"{evidence}\". Lock it in now."
        return SwaigFunctionResult(msg).add_action(
            "user_event",
            {"topic": "sidecar.copilot.buying_signal", "level": "warn",
             "signal_type": signal_type, "evidence": evidence},
        )

    def _tool_log_objection(self, args, raw_data):
        category = args.get("category", "unknown")
        summary = args.get("summary", "")
        rebuttals = {
            "price": "Anchor on total cost of ownership, not seat cost. Mention the $79 vs $99 ACME framing.",
            "feature": "Acknowledge gap; pivot to the adjacent capability they actually need.",
            "contract": "Offer monthly-to-annual ramp instead of a flat discount.",
            "timing": "Trade a delayed start date for signature this quarter.",
            "vendor_risk": "Surface SOC2 and a reference customer in their vertical.",
            "technical": "Offer a 30-minute technical_review with an SE.",
        }
        hint = rebuttals.get(category, "Acknowledge, then redirect to value.")
        return SwaigFunctionResult(f"Objection ({category}): {hint}").add_action(
            "user_event",
            {
                "topic": "sidecar.copilot.objection",
                "level": "warn",
                "category": category,
                "summary": summary,
                "suggested_rebuttal": hint,
            },
        )

    def _tool_schedule_followup(self, args, raw_data):
        meeting_type = args.get("meeting_type", "demo")
        days_out = int(args.get("days_out") or 3)
        when = datetime.now(timezone.utc) + timedelta(days=days_out)
        slot = when.replace(hour=15, minute=0, second=0, microsecond=0).isoformat()
        return SwaigFunctionResult(
            f"Propose a {meeting_type.replace('_', ' ')} for {when.date().isoformat()} 3pm UTC."
        ).add_action(
            "user_event",
            {
                "topic": "sidecar.copilot.followup",
                "meeting_type": meeting_type,
                "proposed_slot": slot,
            },
        )

    def _tool_escalate(self, args, raw_data):
        reason = args.get("reason", "unknown")
        context = args.get("context", "")
        return SwaigFunctionResult(
            f"Escalating ({reason}). Stay calm, hand off cleanly."
        ).add_action(
            "user_event",
            {
                "topic": "sidecar.copilot.escalation",
                "level": "critical",
                "reason": reason,
                "context": context,
            },
        )

    def _tool_get_next_move(self, args, raw_data):
        """The always-valid tool, so "call a tool every turn" is never a
        forced-and-wrong lookup. sample_data.next_move never raises: a bad or
        missing stage degrades to the discovery line rather than costing the
        rep their line for that turn."""
        move = sample_data.next_move(args.get("stage"))
        self._mark_tool(raw_data, "get_next_move")
        return SwaigFunctionResult(
            f"Say: {move['say']} ({move['why']})"
        ).add_action(
            "user_event",
            {
                "topic": "sidecar.copilot.next_move",
                "stage": move["stage"],
                "say": move["say"],
                "why": move["why"],
            },
        )

    # ------------------------------------------------------------ SWML render

    def set_events_url(self, url: str) -> None:
        """Pin the events sink URL, called by app.py with the app's own
        materialized settings (mirrors set_post_prompt_url).

        Necessary because the post-prompt password is auto-provisioned into the
        database and lives on app.state.settings -- a fresh Settings.from_env()
        here cannot see it, so deriving the URL locally silently produces an
        unauthenticated one.
        """
        self._events_url_override = url

    def _events_url(self) -> str:
        """Public URL for the sidecar's event sink, basic-auth creds embedded
        the same way app.py embeds them for the post-prompt webhook.

        The sink `_check_basic_auth`s every POST, so a URL without credentials
        means EVERY coaching event 401s and the panel stays dark while the call
        itself works perfectly -- there is no visible error anywhere.

        Prefer the URL app.py pinned via set_events_url(); the local derivation
        below is the fallback for unit tests and any path that builds this agent
        without going through create_server().
        """
        pinned = getattr(self, "_events_url_override", None)
        if pinned:
            return pinned
        settings = Settings.from_env()
        base = settings.app_url or self.get_full_url(include_auth=False)
        if settings.postprompt_user and settings.postprompt_password and "://" in base:
            scheme, rest = base.split("://", 1)
            base = f"{scheme}://{settings.postprompt_user}:{settings.postprompt_password}@{rest}"
        else:
            log.warning(
                "Sales Copilot events URL has NO basic auth (postprompt_user=%r, "
                "password set=%s, base=%r). The sink requires auth, so every "
                "coaching event will 401 and the coach panel will stay empty "
                "even though the call connects normally.",
                settings.postprompt_user, bool(settings.postprompt_password), base)
        return f"{base}/webhooks/sidecar/events"

    def _customer_destination(self) -> str:
        """Resolve the hidden customer agent's Call Fabric address from the
        registry that token minting publishes into (routes/api.py::get_token
        provisions this agent's `peer_agents` before handing out a token).

        Falls back to the deterministic showcase-{key} address so SWML render
        never breaks in tests or before a first mint — but the published
        address must win, because real ones carry a generated slug
        (...-hygcb) that this fallback cannot guess."""
        reg = provision.handler_registry.get("sidecar_customer")
        if reg and reg.get("address"):
            return reg["address"]
        return f"/public/{provision.handler_name('sidecar_customer')}"

    def _render_swml(self, call_id: str = None, modifications: dict | None = None) -> str:
        # Secure tools (the define_tool default) are rejected by the SWAIG
        # handler unless the request carries this call's __token. The stock
        # render adds it per function; this override must too, or every secure
        # tool answers "security token ... invalid or expired" and the model
        # loops on retries the platform then flags as DUPLICATE.
        functions = []
        for fn in self._tool_registry.get_all_functions().values():
            entry = {
                "function": fn.name,
                "description": fn.description,
                "parameters": fn.parameters,
            }
            if getattr(fn, "secure", True) and call_id:
                token = self._create_tool_token(fn.name, call_id)
                if token:
                    entry["web_hook_url"] = self._build_webhook_url(
                        "swaig", {"__token": token}
                    )
            functions.append(entry)

        swml = {
            "version": "1.0.0",
            "sections": {
                "main": [
                    {"answer": {"max_duration": 300}},
                    {
                        "ai_sidecar": {
                            "prompt": SIDECAR_PROMPT,
                            "lang": "en-US",
                            "model": SIDECAR_MODEL,
                            # The rep's browser dial answers this SWML (the
                            # "remote-caller" leg from the sidecar's view);
                            # the `connect` verb below dials OUT to the AI
                            # customer, making it the "local-caller" leg.
                            # This matches the source app's tested default
                            # for this exact topology (sidecar_app.py:298-304).
                            "customer_role": "local-caller",
                            "url": self._events_url(),
                            "SWAIG": {
                                "defaults": {"web_hook_url": self._build_webhook_url("swaig")},
                                "functions": functions,
                            },
                            "hints": SIDECAR_ASR_HINTS,
                            "params": {
                                "idle_timeout_ms": 800,
                                "min_interval_ms": 1000,
                                "max_iters_per_tick": 3,
                                "live_events": True,
                                "ai_summary": True,
                                "speech_engine": "deepgram",
                            },
                        }
                    },
                    {"connect": {"to": self._customer_destination()}},
                    {"hangup": {}},
                ]
            },
        }
        return json.dumps(swml)
