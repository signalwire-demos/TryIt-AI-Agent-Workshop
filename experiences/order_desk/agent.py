"""One agent definition. Chat and voice both run it.

Ported from signalwire-demos/chat-order-status (upstream). The furniture
order desk answers exactly one job: where is my order. What changes here is
how a conversation moves between text and voice: the page places a browser
call (no dial-out), and the agent learns what the other medium already
established through `ConversationStore` + a per-request prompt section.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from signalwire import AgentBase, SwaigFunctionResult

from experiences.common import ShowcaseAgentMixin
from experiences.order_desk.store import ConversationStore

log = logging.getLogger(__name__)

ORDERS_FILE = Path(__file__).with_name("orders.json")
STORE = ConversationStore()   # one per process; app.py exposes it on app.state


def root_for(raw: dict | None) -> str | None:
    """Which thread a tool call belongs to. Voice legs dialed from the page
    carry `handoff_root` in userVariables; either transport carries it in
    global_data once _inject_context has seeded it; chat legs may also carry
    conversation_id (root or root.N); a bare voice call falls back to its
    call_id."""
    raw = raw or {}
    uv = ShowcaseAgentMixin.extract_user_vars(raw) or {}
    if uv.get("handoff_root"):
        return str(uv["handoff_root"])
    # global_data is echoed back on every SWAIG POST, and _inject_context
    # seeds handoff_root into it from the config_url query param, so this
    # branch carries the thread on the chat transport without depending on
    # a `conversation_id` field in the Chat API's SWAIG envelope.
    gd = raw.get("global_data") or {}
    if gd.get("handoff_root"):
        return str(gd["handoff_root"])
    if raw.get("conversation_id"):
        return ConversationStore.root_id(raw["conversation_id"])
    if raw.get("call_id"):
        return str(raw["call_id"])
    return None


class OrderDeskAgent(ShowcaseAgentMixin, AgentBase):
    def __init__(self, store: ConversationStore | None = None, **kwargs):
        super().__init__(name="order_desk", route="/agents/order_desk", **kwargs)
        self.store = store if store is not None else STORE
        self.orders = json.loads(ORDERS_FILE.read_text())

        self.prompt_add_section(
            "Personality",
            "You are the order desk for a furniture retailer. You are brief and exact.")
        self.prompt_add_section("Rules", body="", bullets=[
            "Answer only questions about order status, delivery dates and delivery address.",
            "Always call lookup_order before stating anything about an order. "
            "When the order number is already known from What you already know, "
            "call it with that number right away.",
            "Never guess an order number. Ask for it, unless the section named "
            "What you already know lists one; then use that number without asking.",
            "If asked about anything else, say that you only handle order status.",
            "On a voice call, if the customer asks for something in writing, a link, "
            "or to continue by text, call continue_in_chat.",
        ])
        self.set_post_prompt("Summarize in two sentences what the customer asked and what was resolved, "
                             "naming the order number if one came up.")

        self.define_tool(
            name="lookup_order",
            description="Look up an order by its number.",
            parameters={"order_number": {"type": "string", "description": "The order number, digits only."}},
            handler=self._lookup, secure=False)
        self.define_tool(
            name="continue_in_chat",
            description="Move this conversation from the phone call to text chat on the customer's screen. "
                        "Use when the customer asks for something written down or to continue by text.",
            parameters={"reason": {"type": "string", "description": "Why the customer wants to switch."}},
            handler=self._continue_in_chat, secure=False)

        self.set_dynamic_config_callback(self._inject_context)
        self.showcase_setup()

    def on_swml_request(self, request_data=None, callback_path=None, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    # -- per-request context ---------------------------------------------
    def _inject_context(self, query_params, body_params, headers, agent):
        # Spec 4.2: roots older than the idle timeout are evicted on access.
        # This is the voice side's access point, the way routes/chat_api.py
        # _store() is the chat side's.
        self.store.evict_idle(900)
        root = (query_params or {}).get("handoff")
        if not root:
            uv = self.extract_user_vars(body_params or {}) or {}
            root = uv.get("handoff_root")
        if not root:
            return
        agent.update_global_data({"handoff_root": str(root)})
        text = self.store.context_text(str(root))
        if not text:
            return
        # Without help the Rules section wins over this one: the agent
        # greets generically and asks again for an order number it already
        # has. So the Rules bullets name this section as the exception (see
        # __init__), and the body below tells the agent what to DO with the
        # number rather than only what not to ask for.
        number = self.store.known(str(root)).get("order_number")
        opener = (f" Open the conversation by confirming you are continuing with "
                  f"order {number} when an order number is listed, and" if number else "")
        agent.prompt_add_section(
            "What you already know",
            text + opener + " do not ask for anything listed above; confirm it instead."
            if number else
            text + " Do not ask for anything listed above; confirm it instead.")

    # -- tools -------------------------------------------------------------
    def _lookup(self, args, raw):
        number = str((args or {}).get("order_number", "")).strip()
        order = self.orders.get(number)
        if order is None:
            return SwaigFunctionResult(f"No order {number} found.")
        root = root_for(raw)
        if root:
            self.store.remember(root, order_number=number, address=order["address"],
                                status=order["status"], eta=order["eta"])
        items = ", ".join(order["items"])
        return SwaigFunctionResult(
            f"Order {number}: {items}. Status {order['status']} with {order['carrier']}, "
            f"expected {order['eta']}, delivering to {order['address']}.")

    def _continue_in_chat(self, args, raw):
        root = root_for(raw)
        reason = str((args or {}).get("reason", "")).strip()
        if root:
            self.store.capture(root, "voice", f"The customer asked to continue by chat: {reason}." if reason else None)
        # The goodbye goes out as a `say` ACTION, not as the response text.
        # Response text is spoken by the LLM asynchronously, so a hangup
        # action fired while it was still talking would cut the call off
        # mid-sentence. Actions run in order, so say-then-hangup guarantees
        # the caller hears the whole thing (see experiences/guacamole/agent.py
        # complete_order for the same pattern).
        result = SwaigFunctionResult(
            "Moving the customer to chat; the line plays, then the call ends.")
        result.say("I am moving us to chat on your screen now, one moment.")
        result.swml_user_event({"type": "handoff", "to": "chat", "root": root or ""})
        result.hangup()
        return result
