"""Shared rails for every Showcase agent: call rows, media URLs, call caps."""
import functools
import logging

import db as dbmod
from config import Settings
from models import Call

logger = logging.getLogger(__name__)

MAX_CALL_SECONDS = 300  # server-enforced cap; client caps at 180s

def _allow_platform_native_tools() -> None:
    """Let steps whitelist the platform's own get_visual_input tool.

    signalwire-sdk 3.4+ rejects a step whose set_functions() names a function
    that is neither a registered SWAIG tool nor in its reserved native set,
    and that set (3.5.1-3.18.2: next_step, change_context, gather_submit) omits
    get_visual_input, which the platform provides when enable_vision is on.
    The workshop finale's "vision" step whitelists it, so on 3.5.1 the video
    route dropped its prompt and failed to render at all. Registering a fake
    tool of that name would shadow the real one, so instead the name is added
    to the SDK's reserved set, which it re-reads on every validation.
    Idempotent, and a no-op on an SDK without the check. Remove once the SDK
    reserves the name itself.
    """
    try:
        from signalwire.core import contexts as _ctx
    except ImportError:
        return
    reserved = getattr(_ctx, "RESERVED_NATIVE_TOOL_NAMES", None)
    if reserved is not None and "get_visual_input" not in reserved:
        _ctx.RESERVED_NATIVE_TOOL_NAMES = frozenset(reserved | {"get_visual_input"})


_allow_platform_native_tools()

# Site vocabulary every agent should recognize (see _add_brand_guardrails).
BRAND_HINTS = ("prompt and pray", "SignalWire", "Sigmond", "SWAIG", "SWML", "DataMap")


class ShowcaseAgentMixin:
    """Mix into AgentBase subclasses. Call showcase_setup() at end of __init__."""

    def showcase_setup(self):
        # No demo call may outlive the cap, even if the browser disappears.
        self.add_answer_verb({"max_duration": MAX_CALL_SECONDS})
        self._media_base = Settings.from_env().app_url
        # Every agent here serves two transports from one config: TTS on
        # calls, and chat bubbles that render text verbatim (textContent by
        # design, so markdown shows as literal asterisks). Plain sentences
        # read correctly on both.
        try:
            self.prompt_add_section(
                "Formatting",
                "Speak and write in plain sentences only. Never use "
                "markdown: no asterisks, bullet or numbered lists, "
                "headings, or bold. Read options and confirmations as "
                "flowing sentences with commas.")
        except Exception:
            pass  # a prompt section must never block an agent from booting
        self._add_brand_guardrails()
        self._instrument_tools()

    def _add_brand_guardrails(self):
        """ASR hints and prompt context for the site's own vocabulary.

        ASR can hear "prompt and pray" (the landing-page slogan) as "PrEP
        and PrEP", and a bare prompt then explains HIV medication. Bias
        recognition toward the brand terms, rewrite that exact mishearing,
        tell the agent what the phrase means, and keep demo agents out of
        medical, legal and financial advice. Runs once per agent from
        __init__, so hints never grow per request.
        """
        try:
            self.add_hints(list(BRAND_HINTS))
            self.add_pattern_hint("prompt and pray", r"\bprep and prep\b",
                                  "prompt and pray", ignore_case=True)
            self.prompt_add_section(
                "SignalWire context",
                "You are a live demo on SignalWire's showcase site. "
                "\"Prompt and pray\" is SignalWire's name for voice AI that "
                "relies on a prompt alone and hopes the model behaves; "
                "SignalWire instead governs the model in code with SWAIG "
                "tools, contexts and steps, and DataMap. If a caller asks "
                "about it, explain that briefly.")
            self.prompt_add_section(
                "Scope",
                "Never give medical, legal or financial advice; say it is "
                "outside this demo and suggest a professional. If a phrase "
                "sounds like an unexpected or off-topic term, ask the caller "
                "to repeat or rephrase it before answering.")
        except Exception:
            pass  # guardrails must never block an agent from booting

    def _instrument_tools(self):
        """Emit a `tool_activity` browser event for every tool call so the live
        console can show request, governing code, and result. Wraps each
        registered handler once, generically, without touching any agent."""
        try:
            funcs = self._tool_registry.get_all_functions()
        except Exception:
            return
        for name, fn in funcs.items():
            handler = getattr(fn, "handler", None)
            if not callable(handler) or getattr(handler, "_sw_instrumented", False):
                continue
            fn.handler = self._wrap_tool(name, handler)

    def _wrap_tool(self, name, handler):
        @functools.wraps(handler)
        def wrapped(*a, **kw):
            result = handler(*a, **kw)
            try:
                args = a[0] if a else kw.get("args", {})
                raw_data = a[1] if len(a) > 1 else kw.get("raw_data", {})
                self._emit_tool_activity(result, name, args, raw_data)
            except Exception:
                pass  # instrumentation must never break a tool call
            return result
        wrapped._sw_instrumented = True
        wrapped._sw_orig = handler
        return wrapped

    @staticmethod
    def _emit_tool_activity(result, name, args, raw_data):
        if not hasattr(result, "swml_user_event"):
            return
        gd = (raw_data or {}).get("global_data", {}) or {}
        response = getattr(result, "response", None)
        if not response:
            try:
                response = result.to_dict().get("response")
            except Exception:
                response = None
        # SDK 3.5 FunctionResult(tool_result=..., tool_prompt=...) carries a
        # dict here; the console shows the fact, not the coaching.
        if isinstance(response, dict):
            response = response.get("tool_result")
        summary = str(response or "").strip()
        if len(summary) > 240:
            summary = summary[:237] + "..."

        # `say` actions are separate from the spoken response and are often the
        # only thing the caller actually hears -- complete_order speaks its
        # goodbye this way so a hangup cannot cut it off. Read the action list
        # BEFORE swml_user_event appends this event's own SWML action to it,
        # otherwise a second emit would read the emitter's own tail.
        says = []
        try:
            for action in result.to_dict().get("action", []) or []:
                if isinstance(action, dict) and isinstance(action.get("say"), str):
                    says.append(action["say"])
        except Exception:
            says = []

        # The demo's own user_event payloads (pizza_started, table_booked,
        # ...) are appended to the action list before this instrumentation
        # runs. On a voice call each is delivered discretely; the AI Chat API
        # keeps only the LAST event of the turn -- this one. Copy them onto
        # the surviving event so chat can replay them into the page
        # (web/apps/_bridge.js). Capped, keeping the newest: with incremental
        # events the tail is what the page needs most.
        app_events = []
        try:
            for action in result.to_dict().get("action", []) or []:
                if not isinstance(action, dict):
                    continue
                for verb in (action.get("SWML", {}) or {}).get(
                        "sections", {}).get("main", []) or []:
                    ue = isinstance(verb, dict) and verb.get("user_event")
                    if isinstance(ue, dict) and isinstance(ue.get("event"), dict):
                        app_events.append(ue["event"])
        except Exception:
            app_events = []
        app_events = app_events[-12:]

        # The AI Chat API delivers only ONE user_event per turn: a tool that
        # calls swml_user_event a second time (its own payload) would have
        # that second event silently win over this one on the wire, so a
        # tool that needs extra fields on the surviving tool_activity event
        # sets result._sw_event_extras instead of emitting its own event.
        # Extras are merged in FIRST so they can never clobber the standard
        # tool_activity keys below.
        event = {}
        extras = getattr(result, "_sw_event_extras", None)
        if isinstance(extras, dict):
            event.update(extras)
        event.update({
            "type": "tool_activity",
            "name": name,
            "args": args or {},
            "result": summary,
            "say": says,
            "app_events": app_events,
            "step": gd.get("current_step"),
        })
        result.swml_user_event(event)

    def media_url(self, filename: str) -> str:
        base = self._media_base or self.get_full_url(include_auth=False)
        return f"{base}/static/{filename}"

    @staticmethod
    def extract_user_vars(request_data: dict) -> dict:
        """userVariables land at vars.userVariables (camelCase) on live
        Call Fabric requests; older/other shapes are kept as fallbacks."""
        rd = request_data or {}
        call = rd.get("call", {}) or {}
        params = call.get("params") or {}
        for candidate in (
            (rd.get("vars") or {}).get("userVariables"),
            call.get("user_variables"),
            call.get("userVariables"),
            params.get("user_variables"),
            params.get("userVariables"),
            (rd.get("vars") or {}).get("user_variables"),
            (rd.get("params") or {}).get("userVariables"),
        ):
            if isinstance(candidate, dict) and candidate:
                return candidate
        return {}

    def record_call_start(self, request_data: dict):
        """Create a Call row for this experience (idempotent, never raises)."""
        call = (request_data or {}).get("call", {}) or {}
        call_id = call.get("call_id")
        if not call_id or dbmod.SessionLocal is None:
            return
        user_vars = self.extract_user_vars(request_data)
        session_id = str(user_vars.get("showcase_session_id") or "") or None
        s = dbmod.SessionLocal()
        try:
            if not s.query(Call).filter_by(call_id=call_id).one_or_none():
                s.add(Call(call_id=call_id, session_id=session_id,
                           experience=self.get_name()))
                s.commit()
        except Exception:
            logger.exception("record_call_start failed")
        finally:
            s.close()
