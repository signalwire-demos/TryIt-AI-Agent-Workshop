"""Concierge: the Showcase tour guide. A SignalWire agent that demos SignalWire."""
import logging
import time

from signalwire import AgentBase, SwaigFunctionResult

import db as dbmod
import sessions
from config import Settings
from experiences.common import ShowcaseAgentMixin
from models import Call
from swx import provision

logger = logging.getLogger(__name__)

DEMO_TITLES = {
    "guacamole": "the drive-thru ordering demo",
    "ginos": "the pizza builder",
    "bobbys": "the restaurant reservation demo",
}

PILLARS = {
    "ai_agents": "AI agents at work: drive-thru ordering, pizza building, restaurant reservations.",
    "beyond_ai": "Beyond AI: SMS confirmations, secure phone payments, outbound calls, live transfer.",
    "observability": "Post-call intelligence: transcripts, summaries, and structured data after every call.",
}

RECOMMENDATIONS = {
    "restaurant": ["ai_agents"],
    "retail": ["ai_agents", "beyond_ai"],
    "healthcare": ["beyond_ai", "observability"],
    "finance": ["beyond_ai", "observability"],
    "default": ["ai_agents", "observability"],
}


class ConciergeAgent(ShowcaseAgentMixin, AgentBase):
    def __init__(self):
        super().__init__(name="concierge", route="/agents/concierge")
        self._setup_prompts()
        self._setup_tools()
        # Static config, set once: add_language/add_hints APPEND to the
        # singleton's persistent lists, so calling them per-request (in
        # on_swml_request) duplicates entries without bound.
        self.add_language(name="English", code="en-US", voice="elevenlabs.adam")
        self.add_hints(["SignalWire", "SWML", "FreeSWITCH", "SIP", "concierge"])
        self.showcase_setup()

    def _setup_prompts(self):
        self.prompt_add_section(
            "Personality",
            "You are Sigmond, the SignalWire Showcase concierge. You are a warm, "
            "sharp guide who works FOR SignalWire and speaks with a visitor who is "
            "evaluating the platform. Keep answers short and conversational: two "
            "or three sentences before pausing for the visitor.")
        self.prompt_add_section(
            "What SignalWire is",
            "SignalWire is AI-native programmable communications infrastructure. "
            "It was built by the creator of FreeSWITCH. One platform provides "
            "voice, video, messaging, SIP trunking, conferencing, recording, and "
            "AI agents, all governed by code. SignalWire does not make AI models; "
            "it makes them usable in real phone and video calls. Customers include "
            "Apple, Sprinklr, and Deutsche Telekom.")
        self.prompt_add_section(
            "Your job",
            "First, greet the visitor and ask their name and what their company "
            "does. Call save_visitor_profile when they tell you. Then explain the "
            "showcase pillars using highlight_pillar as you talk about each one. "
            "When you know their industry, call recommend_demos to point them at "
            "the best experiences. Close by inviting them to explore the demos "
            "and to check the captured-data panel after this call ends. If the "
            "visitor wants to try a specific demo during our call, use "
            "transfer_to_demo to connect them and I will resume when they return.")
        self.set_post_prompt(
            "Return a JSON object summarizing this conversation with keys: "
            "summary (2 sentences), visitor_name, company, industry, "
            "interests (array of topics discussed), recommended_pillars (array).")

    def _setup_tools(self):
        @self.tool(
            name="highlight_pillar",
            description="Visually highlight a showcase pillar on the visitor's screen while you describe it.",
            parameters={"type": "object", "properties": {
                "pillar": {"type": "string", "enum": list(PILLARS.keys()),
                           "description": "Which pillar to highlight"}},
                "required": ["pillar"]})
        def highlight_pillar(args, raw_data):
            pillar = args.get("pillar", "ai_agents")
            result = SwaigFunctionResult(f"Highlighted. {PILLARS.get(pillar, '')}")
            result.swml_user_event({"type": "pillar_highlight", "pillar": pillar,
                                    "timestamp": time.strftime("%H:%M:%S")})
            return result

        @self.tool(
            name="recommend_demos",
            description="Recommend showcase pillars for the visitor's industry and show them on screen.",
            parameters={"type": "object", "properties": {
                "industry": {"type": "string",
                             "description": "The visitor's industry, lowercase, e.g. retail, healthcare"}},
                "required": ["industry"]})
        def recommend_demos(args, raw_data):
            industry = (args.get("industry") or "").lower().strip()
            picks = RECOMMENDATIONS.get(industry, RECOMMENDATIONS["default"])
            names = "; ".join(PILLARS[p] for p in picks)
            result = SwaigFunctionResult(
                f"For {industry or 'your business'}, start with: {names}")
            result.swml_user_event({"type": "recommendations",
                                    "industry": industry, "pillars": picks})
            return result

        @self.tool(
            name="save_visitor_profile",
            description="Save what you learn about the visitor: name, company, industry. Call whenever they share one of these.",
            parameters={"type": "object", "properties": {
                "visitor_name": {"type": "string"},
                "company": {"type": "string"},
                "industry": {"type": "string"}},
                "required": []})
        def save_visitor_profile(args, raw_data):
            global_data = raw_data.get("global_data", {}) or {}
            profile = global_data.get("visitor_profile", {})
            profile.update({k: v for k, v in args.items() if v})
            global_data["visitor_profile"] = profile
            result = SwaigFunctionResult("Noted.")
            result.update_global_data(global_data)
            result.swml_user_event({"type": "profile_updated", "profile": profile})
            return result

        @self.tool(
            name="transfer_to_demo",
            description="Hand the live call off to one of the AI business demos so "
                        "the visitor can try it, then return to you afterward. Use "
                        "when the visitor wants to experience a specific demo.",
            parameters={"type": "object", "properties": {
                "demo": {"type": "string", "enum": list(DEMO_TITLES.keys()),
                         "description": "Which demo to connect the visitor to"}},
                "required": ["demo"]})
        def transfer_to_demo(args, raw_data):
            return self._transfer_to_demo(args, raw_data)

    def _transfer_to_demo(self, args, raw_data):
        key = (args.get("demo") or "").strip()
        title = DEMO_TITLES.get(key, key)

        settings = Settings.from_env()
        session_id = self._resolve_session_id(raw_data)
        rec = sessions.STORE.get(session_id) if session_id else None

        # Prefer the visitor's own connected space so the demo they are
        # handed off to lands in their account. Anonymous visitors fall back
        # to the app's house space, the same way inbound browser-call tokens
        # already do in routes/api.py::get_token -- without it every transfer
        # on an unstable host hit the fallback and the concierge could never
        # actually hand a caller to a demo, which is the whole feature.
        creds = (rec or {}).get("sw_creds") or settings.house_creds
        if not creds:
            # Only reachable when the app itself has no credentials, i.e. it is
            # misconfigured. Not logged at error level from a live call path.
            return SwaigFunctionResult(
                "That demo is not available right now. You can open it yourself "
                "from the gallery whenever you like.")

        try:
            address = provision.ensure_handler(creds, key, settings)["address"]
        except Exception:
            # A real provisioning failure against a connected space. This used
            # to return the same string as the no-creds path above and log
            # nothing, so it was invisible to callers and operators alike.
            # The caller still hears no detail; the operator gets the cause.
            logger.exception("transfer_to_demo: provisioning failed for demo %r", key)
            return SwaigFunctionResult(
                f"I had trouble connecting you to {title} just now. You can open "
                "it from the gallery, or tell me which other demo to show you.")

        result = SwaigFunctionResult(
            f"Connecting you to {title} now. I will be right here when you are done.")
        result.swml_user_event({"type": "handoff", "to": key, "title": title})
        result.swml_transfer(
            address,
            ai_response=(
                f"You are back with your guide after trying {title}. "
                "Ask me anything, or tell me which demo to show you next."),
            final=False)
        return result

    def _resolve_session_id(self, raw_data):
        """Resolve the showcase_session_id for a live SWAIG call.

        SWAIG raw_data is the platform's function-call POST body, which is
        flat (call_id, global_data at the top level) -- NOT the SWML
        request_data shape (call.*, vars.userVariables) that
        extract_user_vars() targets. Try extract_user_vars() first anyway
        (cheap, and correct for the SWML-request-time callers of that
        helper), then fall back to the call_id -> Call row lookup, since
        record_call_start() (on_swml_request) already stamped
        session_id there for this call_id.
        """
        raw_data = raw_data or {}
        sid = (self.extract_user_vars(raw_data) or {}).get("showcase_session_id")
        if sid:
            return str(sid)

        call_id = raw_data.get("call_id") or (raw_data.get("meta_data") or {}).get("call_id")
        if not call_id or dbmod.SessionLocal is None:
            return None
        s = dbmod.SessionLocal()
        try:
            call = s.query(Call).filter_by(call_id=call_id).one_or_none()
            return call.session_id if call else None
        except Exception:
            return None
        finally:
            s.close()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        self.set_param("video_idle_file", "https://mcdn.signalwire.com/videos/2026_sigmond_idle_1080.mp4")
        self.set_param("video_talking_file", "https://mcdn.signalwire.com/videos/2026_sigmond_talking_1080.mp4")
        return super().on_swml_request(request_data, callback_path, request)
