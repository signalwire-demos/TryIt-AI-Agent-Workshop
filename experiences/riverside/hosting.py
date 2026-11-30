"""
Hosts Ava (agent.py) on the Showcase. Nothing in here is about Ava herself.

  TryitRiverside   Ava plus the Showcase rails, the per-request session logic
                   and the debug-event handler that feed the code panel
  hub              the chat gateway and chat-to-call handoff, built on first
                   use from the house space, plus the transcripts of earlier legs
  code_map()       agent.py with the line ranges the code panel lights up
"""
import ast
import asyncio
import os
import re
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from signalwire.ai_chat import AIChatClient, ChatGateway, HandoffRouter
from signalwire.core.capabilities import user_variables

from experiences.common import ShowcaseAgentMixin
from experiences.riverside import agent as ava
from swx import provision

KEY = "healthcare"
ROUTE = "/agents/healthcare"
MAX_SESSIONS = 500   # remembered conversations, least recently used leave first
MAX_CALLS = 2000     # call id -> session entries


def root_of(conversation_id: str) -> str:
    """HandoffRouter names each new leg <id>.1, <id>.2, ...; the session is the bare id."""
    return re.sub(r"(\.\d+)+$", "", conversation_id or "")


class Bounded(OrderedDict):
    """A dict that forgets its least recently written key past `cap`."""

    def __init__(self, cap: int):
        super().__init__()
        self.cap = cap
        self._lock = threading.RLock()

    def __setitem__(self, key, value):
        with self._lock:
            super().__setitem__(key, value)
            self.move_to_end(key)
            while len(self) > self.cap:
                self.popitem(last=False)

    def setdefault(self, key, default=None):
        with self._lock:
            if key not in self:
                self[key] = default
            return self[key]


class RiversideUnavailable(RuntimeError):
    """The house space or the public URL is missing; callers answer 503."""


@dataclass
class Entry:
    fingerprint: tuple
    client: AIChatClient
    gateway: ChatGateway
    handoff: HandoffRouter
    app: FastAPI   # the SDK's routers: POST / (gateway), /escalate, /handoff, /say


class Hub:
    """One gateway and one handoff router for the whole process.

    Built on the first request, once settings and the house creds are known,
    and read by both the HTTP routes and Ava's per-request callback, so the
    handle a page holds and the nonce a call carries meet in the same objects.
    """

    def __init__(self) -> None:
        self.settings = None
        self.key = ""
        self._entry = None
        self._lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self.transcripts = Bounded(MAX_SESSIONS)   # session -> [{"medium", "messages"}, ...]
        self.call_session = Bounded(MAX_CALLS)     # call id -> session
        self.voice_done = Bounded(MAX_SESSIONS)    # session -> Event, set when a call's summary lands

    def configure(self, settings) -> None:
        """Bind to an app's settings and start empty (one call per create_server)."""
        with self._lock:
            self.settings = settings
            self.key = os.getenv("RIVERSIDE_CHAT_KEY") or "pk_" + secrets.token_urlsafe(16)  # public by design
            self._entry = None
            self._reset()

    def public_base(self, fallback: str = "") -> str:
        return ((self.settings.app_url if self.settings else "") or fallback).rstrip("/")

    def entry(self) -> Entry:
        s = self.settings
        creds = s.house_creds if s else None
        if not creds:
            raise RiversideUnavailable("The Healthcare Front Desk runs on our SignalWire Space, which isn't configured on this deployment.")
        if not s.app_url:
            raise RiversideUnavailable("The Healthcare Front Desk needs this app's public URL (APP_URL), which isn't configured.")
        fingerprint = (creds["space"], creds["project_id"], creds["token"], s.app_url)
        with self._lock:
            if self._entry is None or self._entry.fingerprint != fingerprint:
                self._entry = self._build(creds, fingerprint)
            return self._entry

    def _build(self, creds: dict, fingerprint: tuple) -> Entry:
        s = self.settings
        parts = urlsplit(s.app_url)
        client = AIChatClient(project=creds["project_id"], token=creds["token"],
                              url=f"https://{creds['space']}/api/ai/chat")
        gateway = ChatGateway(
            config_url=provision.authed_url(s, ROUTE), client=client, key=self.key,
            allowed_origins=[f"{parts.scheme}://{parts.netloc}"], conversation_timeout=1800,
            max_new_conversations=20, max_turns=80)
        rest = []

        def rest_client():
            if not rest:
                rest.append(provision.client_for(creds))
            return rest[0]

        async def capture_leg(conversation_id, medium):
            """End a leg and keep its transcript, so the next leg can pick up from it."""
            session = root_of(conversation_id)
            if medium == "chat":
                log = await client.log(conversation_id)
                await client.end(conversation_id)
                self.transcripts.setdefault(session, []).append(
                    {"medium": "chat", "messages": gateway.visible_messages(log.messages)})
                return True
            done = self.voice_done.setdefault(session, threading.Event())   # set by on_summary
            return await asyncio.to_thread(done.wait, 7)

        handoff = HandoffRouter(
            gateway=gateway, capture_leg=capture_leg,
            end_call=lambda call_id: asyncio.to_thread(rest_client().calling.end, call_id),
            send_message=lambda call_id, text: asyncio.to_thread(
                rest_client().calling.ai_message, call_id, role="user", message_text=text),
            nonce_ttl=900, max_messages_per_call=50)
        app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        app.include_router(gateway.router())
        app.include_router(handoff.router())
        return Entry(fingerprint, client, gateway, handoff, app)


hub = Hub()


def progress(session: str) -> dict:
    """Rebuild Ava's state for a session from the tools that already ran."""
    state, last_step, looked_up_upcoming = {}, None, False
    for e in list(ava.EVENTS.get(session, [])):
        name, args = e.get("name"), e.get("args") or {}
        if e.get("kind") == "step":
            last_step = name
        elif name == "lookup_patient":
            state["patient"] = {k: v for k, v in args.items() if v}
            if e.get("result"):
                state["record"] = e["result"]
        elif name in ("book_appointment", "reschedule_appointment"):
            state["appointment"] = args.get("slot")
            state["resolved"] = True
        elif name == "get_upcoming_appointment":
            state["upcoming"] = (e.get("result") or {}).get("upcoming")
            looked_up_upcoming = True
        elif name == "message_care_team":
            state["care_message"] = args.get("question")
            state["resolved"] = True
        elif name == "route_request":
            # A new request after one was resolved (asked from wrap_up) is open until its own tool runs.
            state.pop("resolved", None)
            looked_up_upcoming = False
    # Reading the upcoming visit is a whole request when it ends at wrap_up, not when it moved on to a reschedule.
    if looked_up_upcoming and last_step in ("upcoming", "wrap_up"):
        state["resolved"] = True
    return state


class TryitRiverside(ShowcaseAgentMixin, ava.RiversideIntakeAgent):
    # The summary feeds the handoff (see on_summary), so the shared post-prompt sink must not replace it.
    owns_post_prompt = True

    def __init__(self):
        super().__init__()
        self.enable_debug_events(level=1)
        self.on_debug_event(self._on_debug)
        self.set_dynamic_config_callback(self._per_request)
        self.showcase_setup()

    def _instrument_tools(self):
        # The mixin's functools.wraps wrapper exposes the typed signature of @AgentBase.tool handlers,
        # so the SDK calls it with keyword arguments the typed wrapper rejects ("missing ... 'args'").
        # Every tool then fails through the SWAIG route. Riverside's code panel shows tool activity instead.
        return

    def on_swml_request(self, request_data=None, callback_path=None, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    def on_summary(self, summary, raw_data=None):
        super().on_summary(summary, raw_data)
        raw_data = raw_data or {}
        if raw_data.get("conversation_type") != "chat":   # a call ended: keep what was said
            session = ava.session_of(raw_data)
            said = [{"role": m["role"], "content": m["content"]} for m in raw_data.get("call_log", [])
                    if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
            hub.transcripts.setdefault(session, []).append({"medium": "voice", "messages": said})
            hub.voice_done.setdefault(session, threading.Event()).set()

    def _on_debug(self, event_type, body):
        """Log each step change by name for the code panel.

        Chat sends {"new_step": <index>, "call_id"}; a call sends
        {"call_info": {"call_id"}, "step_change": {"to_step": <name>, "trigger"}}.
        """
        if event_type == "step_change":
            steps = list(self._contexts_builder.get_context("default")._steps)
            i = body.get("new_step")
            name = steps[i] if isinstance(i, int) and 0 <= i < len(steps) else None
            call_id, trigger = body.get("call_id", ""), body.get("trigger")
        elif isinstance(body.get("step_change"), dict):
            name = body["step_change"].get("to_step")
            call_id, trigger = (body.get("call_info") or {}).get("call_id", ""), body["step_change"].get("trigger")
        else:
            return
        if name:
            session = hub.call_session.get(call_id) or root_of(call_id)
            ava.log_event({"call_id": session}, "step", name, trigger=trigger)

    def _per_request(self, query_params, body_params, headers, req_agent):
        """Tag each leg with its session; on the leg's first fetch, hand it the earlier legs.

        The SDK runs this on every request, including tool calls and the summary, which carry
        no chat handle. Those keep the session the leg already has.
        """
        body = body_params or {}
        uv = user_variables(body)
        call_id = (body.get("call") or {}).get("call_id") or body.get("call_id") or ""
        try:
            entry = hub.entry()
        except RiversideUnavailable:
            entry = None
        if body.get("conversation_type") == "chat":
            session = root_of(body.get("conversation_id") or call_id)
        elif uv.get("chat_handle") and entry:
            try:
                session = root_of(entry.gateway.read_handle(uv["chat_handle"]))
            except Exception:
                session = call_id
        else:
            session = hub.call_session.get(call_id, call_id)
        if not session:
            return
        if call_id:
            hub.call_session[call_id] = session
        if body.get("function") or "post_prompt_data" in body:   # a tool call or the summary
            return
        if uv.get("handoff_nonce") and call_id and entry:
            entry.handoff.register(uv["handoff_nonce"], conversation_id=session, call_id=call_id)
            hub.voice_done.pop(session, None)

        state = progress(session)
        req_agent.set_global_data({"session": session, **state})
        earlier = hub.transcripts.get(session, [])
        if earlier:
            lines = [f"[{leg['medium']}] {m['role']}: {m['content']}" for leg in earlier for m in leg["messages"]]
            req_agent.prompt_add_section(
                "Earlier in this conversation",
                "The person already talked with you. Pick up where it left off; do not greet them again "
                "or repeat questions they answered.\n" + "\n".join(lines[-40:]))
            # Skip what's settled: a resolved request goes to wrap_up, a known patient to triage.
            step = "wrap_up" if state.get("resolved") else "triage" if state.get("patient") else None
            if step:
                req_agent._contexts_builder.get_context("default").set_initial_step(step)
                ava.log_event({"call_id": session}, "step", step, trigger="picked_up")


# ---- agent.py with the line ranges the code panel lights up ----------------------
TOOLS = ("lookup_patient", "route_request", "check_availability", "book_appointment", "get_upcoming_appointment",
         "reschedule_appointment", "message_care_team", "on_summary")


def _chain_calls(node):
    """Every call in a statement like ctx.add_step("a").set_text(...).set_end(True)."""
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        yield node
        node = node.func.value


@lru_cache(maxsize=1)
def code_map() -> dict:
    path = Path(ava.__file__)
    source = path.read_text()
    anchors = {}
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef) and node.name in TOOLS:
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            anchors["post_prompt" if node.name == "on_summary" else node.name] = [start, node.end_lineno]
        elif isinstance(node, ast.Expr):   # one statement is one step, however many lines it spans
            for call in _chain_calls(node.value):
                first = call.args[0] if call.args else None
                if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                    continue
                if call.func.attr == "add_step":
                    anchors["step:" + first.value] = [node.lineno, node.end_lineno]
                elif call.func.attr == "prompt_add_section" and first.value == "Role":
                    anchors["role"] = [node.lineno, node.end_lineno]
    return {"source": source, "anchors": anchors}
