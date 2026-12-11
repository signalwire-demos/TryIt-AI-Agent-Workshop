"""Single source of truth for every Showcase experience."""
import os
from pathlib import Path

_HERE = Path(__file__).parent


def _loc(*relative: str) -> int:
    return sum((_HERE / r).read_text().count("\n") for r in relative)


# Menu section for the workshop, the Post-Prompt Viewer and the recipes. One
# name, used by the registry entries, RAIL_GROUP_ORDER and /api/nav alike.
LEARN_GROUP = "Learn the SDK"


def _ext(key: str, default: str) -> str:
    """External URL for a link-out demo, overridable per key via env
    (SHOWCASE_LINKOUT_SANTA etc.) so real deployment URLs can replace the
    GitHub defaults without a code change."""
    return os.getenv(f"SHOWCASE_LINKOUT_{key.upper()}", default)


def _concierge_factory():
    from experiences.concierge.agent import ConciergeAgent
    return ConciergeAgent()


def _guacamole_factory():
    from experiences.guacamole.agent import GuacamoleAgent
    return GuacamoleAgent()


def _ginos_factory():
    from experiences.ginos.agent import GinosAgent
    return GinosAgent()


def _coffee_shop_factory():
    from experiences.coffee_shop.agent import CoffeeShopAgent
    return CoffeeShopAgent()


def _bobbys_factory():
    from experiences.bobbys.agent import BobbysAgent
    return BobbysAgent()


def _afterhours_factory():
    from experiences.afterhours.agent import AfterHoursAgent
    return AfterHoursAgent()


def _santa_factory():
    from experiences.santa.agent import SantaAgent
    return SantaAgent()


def _pathfinder_factory():
    from experiences.pathfinder.agent import PathfinderAgent
    return PathfinderAgent()


def _pathfinder_ivr_factory():
    from experiences.pathfinder_ivr.agent import PathfinderIvrAgent
    return PathfinderIvrAgent()


def _qa_caller_factory():
    from experiences.qa_caller.agent import QaCallerAgent
    return QaCallerAgent()


def _blackjack_factory():
    from experiences.blackjack.agent import BlackjackDealer
    return BlackjackDealer()


def _chess_factory():
    from experiences.chess.agent import ChessAgent
    return ChessAgent()


def _utility_factory():
    from experiences.utility.agent import VoltElectricAgent
    return VoltElectricAgent()


def _sidecar_factory():
    from experiences.sidecar.agent import SidecarCoachAgent
    return SidecarCoachAgent()


def _sidecar_customer_factory():
    from experiences.sidecar_customer.agent import SidecarCustomerAgent
    return SidecarCustomerAgent()


def _order_desk_factory():
    from experiences.order_desk.agent import OrderDeskAgent
    return OrderDeskAgent()


def _cinebot_factory():
    from experiences.cinebot.agent import CinebotAgent
    return CinebotAgent()


def _cabby_factory():
    from experiences.cabby.agent import CabbyAgent
    return CabbyAgent()


def _housecall_factory():
    from experiences.housecall.agent import HouseCallAgent
    return HouseCallAgent()


def _penny_factory():
    from experiences.penny.agent import PennyAgent
    return PennyAgent()


def _riverside_factory():
    from experiences.riverside.hosting import TryitRiverside
    return TryitRiverside()


def _assistant_live_factory():
    from experiences.assistant_live.agent import AssistantLiveAgent
    return AssistantLiveAgent()


def _insurance_claims_factory():
    from experiences.insurance_claims.agent import InsuranceAgent
    return InsuranceAgent()

EXPERIENCES = [
    {
        "key": "concierge",
        # Hidden on request (2026-08-06): "Meet your guide" is pulled from the
        # menu and the overview index for now, and /experiences/concierge 404s
        # like any other hidden key. The agent itself stays registered and
        # dialable at /agents/concierge (hidden never gated agent registration
        # -- see sidecar_customer), so nothing is torn down and un-hiding is a
        # one-line revert. rail_groups() still pins concierge first in its
        # group, which is a no-op while this flag is set.
        "hidden": True,
        "title": "Meet your guide",
        "tagline": "Call our AI concierge from your browser. It explains the "
                   "platform and points you to the demos that fit your business.",
        "route": "/agents/concierge",
        "template": "concierge.html",
        "source_repo": "https://github.com/signalwire-demos/example",
        "video": True,
        "voice": "elevenlabs.adam",
        "loc": _loc("concierge/agent.py"),
        "tool_count": 4,
        "agent_factory": _concierge_factory,
        # Demos transfer_to_demo can hand this call off to. A guest token is
        # scoped to the addresses it names, so a token minted for the concierge
        # alone cannot move its own browser leg to a demo — the tool returns a
        # perfectly good transfer and the platform refuses it, which sounds
        # exactly like "Connecting you to the pizza builder now" followed by
        # silence. These keys MUST stay in step with the concierge agent's
        # DEMO_TITLES; tests/test_concierge_transfer.py fails if they drift.
        "transfer_targets": ("guacamole", "ginos", "bobbys"),
        "snippet": '''@self.tool(
    name="recommend_demos",
    description="Recommend showcase pillars for the visitor's industry.",
    parameters={"type": "object", "properties": {
        "industry": {"type": "string"}}, "required": ["industry"]})
def recommend_demos(args, raw_data):
    picks = RECOMMENDATIONS.get(args["industry"], RECOMMENDATIONS["default"])
    result = SwaigFunctionResult(f"Start with: {picks}")
    result.swml_user_event({"type": "recommendations", "pillars": picks})
    return result''',
        "positioning": "The call, the routing, and the AI run on one platform, "
                        "so state never leaves the conversation.",
        "features": [
            {"label": "One call, many agents",
             "body": "Ask to try a demo and the guide hands the live call to that "
                     "agent, then takes it back. The platform routes the whole conversation."},
            {"label": "The guide is a live agent",
             "body": "This tour is voice AI answering over WebRTC in your browser. "
                     "No phone, no install, no credentials."},
            {"label": "See what it captured",
             "body": "When the call ends, the structured data the conversation "
                     "produced appears in seconds."},
        ],
        "channel": "video",
        "group": "AI agents at work",
        "live": True,
        "thumb": "🤖",
        "external_url": None,
        "say_this": "show me what SignalWire can do",
        "code_answers": "recommend_demos()",
    },
    {
        "key": "sidecar",
        "title": "Sales Copilot",
        # House-only, not un-dialable. The SWML `connect`s to a Call Fabric
        # address in the SAME space, so a copy provisioned into a visitor's
        # own space would strand mid-demo with no far leg to answer. Running
        # it on the house space instead keeps both legs together, so the demo
        # works for everyone — including visitors who have connected a space,
        # who simply do not spend their own minutes on this one.
        #
        # This is deliberately NOT `provisionable: False`; that flag means
        # "never mintable at all" and still applies to pathfinder, whose
        # browser leg would be a third party on a machine-to-machine call.
        "house_only": True,
        # Peers whose SWML handler must exist on the same space before this
        # experience can be dialed. Provisioned at mint time, so the far leg
        # is always pointed at the current deployment instead of drifting to
        # whatever URL happened to be live when it was last touched.
        "peer_agents": ("sidecar_customer",),
        "tagline": "Take a live sales call while a hidden AI buyer pushes "
                   "back and a silent coach feeds you the counter in real time.",
        "route": "/agents/sidecar",
        "template": "sidecar.html",
        "source_repo": "https://github.com/signalwire-demos/sidecar",
        "video": False,
        "voice": "",
        "loc": _loc("sidecar/agent.py"),
        "tool_count": 8,
        "agent_factory": _sidecar_factory,
        "snippet": '''@self.tool(
    name="lookup_competitor",
    description="Look up competitive intelligence for a named competitor.",
    parameters={"type": "object", "properties": {
        "competitor": {"type": "string"}}, "required": ["competitor"]})
def lookup_competitor(args, raw_data):
    record = sample_data.lookup_competitor(args["competitor"])
    pitch = f"{record['pricing']} We win {record['win_rate_vs_us']:.0%} head-to-head."
    return SwaigFunctionResult(pitch).add_action("user_event", {
        "topic": "sidecar.copilot.competitor", "data": record})''',
        # Every experience must carry a positioning line (see
        # tests/test_registry_features.py), so this slot stays. It must not
        # repeat the tagline or the first feature blurb, which sit directly
        # above it. It says the thing neither of them says: you stay the one
        # who decides.
        "positioning": "A model that only advises can be overruled. Nothing it "
                       "suggests reaches the customer unless you choose to say it.",
        "features": [
            {"label": "Two AI agents on one call",
             "body": "One plays the buyer and pushes back. The other listens to "
                     "both sides and streams talking points to your screen, and "
                     "the buyer never knows it is there."},
            {"label": "Governed talking points, not guesses",
             "body": "Every competitor pitch and objection rebuttal comes from "
                     "curated customer records and competitor research, not the "
                     "model's memory."},
            {"label": "One tool, one job",
             "body": "Competitor lookup, account status, buying signals, "
                     "objections, follow-ups, and escalation each log a "
                     "structured event your code can act on."},
            {"label": "Competitor alerts as they are spoken",
             "body": "A deterministic detector reads the transcript stream "
                     "and the coach's own flag_competitor tool reads the "
                     "model; both land in one alert with the words still to "
                     "come when it fired."},
        ],
        "channel": "voice",
        "group": "AI agents at work",
        "live": True,
        "post_call": "sidecar_events",
        "thumb": "🎧",
        "external_url": None,
        "say_this": "our renewal is coming up and ACME is cheaper",
        "code_answers": "lookup_competitor() → coach card",
    },
    {
        "key": "sidecar_customer",
        "title": "Sales Copilot buyer",
        "tagline": "The hidden AI buyer that answers the far leg of the "
                   "Sales Copilot demo. Not a standalone experience.",
        "route": "/agents/sidecar_customer",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/sidecar",
        "video": False,
        "voice": "elevenlabs.rachel",
        "loc": _loc("sidecar_customer/agent.py"),
        "tool_count": 0,
        "agent_factory": _sidecar_customer_factory,
        "snippet": "",
        "positioning": "A believable buyer persona gives the coach something "
                       "real to react to, without a second visitor on the line.",
        "features": [
            {"label": "One persona, two objections",
             "body": "Jordan Mills raises a price objection and a contract-"
                     "length objection, then warms up if the rep answers them."},
            {"label": "Hidden by design",
             "body": "This entry is excluded from the rail and the overview; "
                     "it exists only so the Sales Copilot demo has a live "
                     "call to coach."},
        ],
        "channel": "voice",
        "group": "AI agents at work",
        "live": True,
        "hidden": True,
        "thumb": "🕵",
        "external_url": None,
        "say_this": "the hidden buyer voice for the Sales Copilot demo",
        "code_answers": "n/a, hidden agent",
    },
    {
        "key": "order_desk",
        "title": "Order Desk",
        "tagline": "Ask by text, finish by voice. Or the other way round.",
        "route": "/agents/order_desk",
        "template": "order_desk.html",
        "source_repo": "https://github.com/signalwire-demos/chat-order-status",
        "video": False,
        "voice": "",
        "loc": _loc("order_desk/agent.py"),
        "tool_count": 2,
        "agent_factory": _order_desk_factory,
        "snippet": (
            "self.define_tool(name=\"lookup_order\", ..., handler=self._lookup)\n"
            "self.set_dynamic_config_callback(self._inject_context)  # chat or voice, same memory"),
        "positioning": "One agent definition answers in a chat panel and on a phone call. "
                       "When the customer switches, the code carries what was established; "
                       "the model never has to remember across media.",
        "features": [
            {"label": "One agent, two channels",
             "body": "The chat panel and the browser call run the same SWML document. "
                     "There is no second prompt to keep in sync."},
            {"label": "The switch keeps the thread",
             "body": "Order number and address collected by text are already known on the call, "
                     "and the other way round. A per-request prompt section carries them."},
            {"label": "Code owns the scope",
             "body": "The agent answers order status and nothing else. Every answer starts with a "
                     "lookup_order call your code serves."},
        ],
        "channel": "voice+chat",
        "chat": True,
        "group": "AI agents at work",
        "live": True,
        "thumb": "📦",
        "external_url": None,
        "say_this": "Where is order 4417?",
        "code_answers": "lookup_order(4417) → out for delivery, Northline, today before 6pm",
    },
    {
        "key": "healthcare",
        "title": "Healthcare Front Desk",
        "tagline": "Chat with a clinic's AI front desk about a visit, a reschedule, or a question "
                   "for the care team, then switch to a call mid-conversation. The code it runs lights up beside it.",
        "route": "/agents/healthcare",
        "source_repo": "https://github.com/signalwire-demos/healthcare-front-desk",
        "video": False,
        "voice": "elevenlabs.rachel",
        "loc": _loc("riverside/agent.py"),
        "tool_count": 6,
        "agent_factory": _riverside_factory,
        "snippet": '''ctx.add_step("intake").set_functions([]).set_gather_info(output_key="patient", completion_action="next_step")
ctx.add_step("verify").set_functions(["lookup_patient"]).set_valid_steps(["triage"])
ctx.add_step("triage").set_functions([]).set_valid_steps(["upcoming", "reschedule", "care_team", "schedule"])
# one branch: the caller's request picks the next step
ctx.add_step("schedule").set_functions(["check_availability", "book_appointment"]).set_valid_steps(["wrap_up"])
ctx.add_step("wrap_up").set_functions([]).set_end(True)''',
        "positioning": "One agent answers the chat and the call. Your code runs the steps; the model fills in the words.",
        "features": [
            {"label": "Chat first, voice when you want it",
             "body": "Start by text. Press Call and the same agent picks up the conversation "
                     "by voice without asking anything twice."},
            {"label": "Watch the code run",
             "body": "The page shows the agent's real source and highlights each step and tool "
                     "as it runs, with the inputs and results."},
            {"label": "Code owns the record",
             "body": "The patient lookup, the booking, the reschedule, the care-team message, and the summary "
                     "come from code. The model cannot double-book or invent a patient."},
        ],
        "channel": "voice+chat",
        "group": "AI agents at work",
        "live": True,
        "hosted_ui": True,
        "house_only": True,
        "thumb": "🩺",
        "external_url": None,
        "say_this": "I'm Nick Smith, born March 4, 1988",
        "code_answers": "lookup_patient() → RFH-10422, then code routes the request",
    },
    {
        "key": "guacamole",
        "title": "Order at the drive-thru",
        "tagline": "Order a full meal at an AI drive-thru. Watch the order "
                   "build itself on screen while you talk.",
        "route": "/agents/guacamole",
        "template": "guacamole.html",
        "source_repo": "https://github.com/signalwire-demos/holyguacamole",
        "video": True,
        "voice": "elevenlabs.adam",
        "loc": _loc("guacamole/agent.py"),
        "tool_count": 10,
        "agent_factory": _guacamole_factory,
        "snippet": '''@self.tool(
    name="upgrade_to_combo",
    wait_file="/static/guacamole/keyspressing.mp3",
    description="Upgrade individual items to a combo meal",
    parameters={"type": "object", "properties": {
        "combo_type": {"type": "string",
            "description": "Type of combo: 'taco', 'burrito', or 'both'"}},
        "required": ["combo_type"]})
def upgrade_to_combo(args, raw_data):
    """Replace individual items with a combo meal to save money"""
    order_state, global_data = get_order_state(raw_data)
    combo_type = args["combo_type"].lower()
    ...
    result.add_action("user_event", {
        "type": "combo_upgraded",
        "items": order_state["items"],
        "savings": savings,
    })''',
        "positioning": "The model handles language. Your code handles truth.",
        "features": [
            {"label": "The conversation drives the screen",
             "body": "As you order by voice, the agent calls tools that build and "
                     "price your order on screen in real time."},
            {"label": "Code owns the order, not the model",
             "body": "Totals, combos, and what can be added are decided by "
                     "deterministic code. The model proposes, the code confirms."},
            {"label": "Governed, not guardrailed",
             "body": "The model never holds authority over the order, so it cannot "
                     "confirm what the rules forbid. Prompt and pray hopes the model behaves."},
        ],
        "channel": "video",
        "group": "AI agents at work",
        "live": True,
        "hosted_ui": True,
        "thumb": "🥑",
        "external_url": None,
        "say_this": "two tacos and a guacamole dip",
        "code_answers": "add_item() → order updated",
    },
    {
        "key": "ginos",
        "title": "Gino's Pizza",
        "tagline": "Build a pizza with your voice. Every crust, sauce, and "
                   "topping appears on screen as you say it.",
        "route": "/agents/ginos",
        "template": "ginos.html",
        "source_repo": "https://github.com/signalwire-demos/ginospizza",
        "video": False,
        "voice": "inworld.Gianni",
        "loc": _loc("ginos/agent.py", "ginos/menu.py", "ginos/pizza_builder.py"),
        "tool_count": 30,
        "agent_factory": _ginos_factory,
        "snippet": '''@self.tool(
    name="add_topping",
    description="Add a topping to the current pizza. Can specify amount "
                 "(light/normal/extra) and placement (full/left/right).",
    parameters={"type": "object", "properties": {
        "topping": {"type": "string", "enum": list(TOPPINGS.keys())},
        "placement": {"type": "string", "enum": TOPPING_PLACEMENTS},
        "amount": {"type": "string", "enum": TOPPING_AMOUNTS}},
        "required": ["topping"]},
    wait_file="/static/ginos/keyspressing.mp3")
def add_topping(args, raw_data):
    cp["toppings"].append({"name": topping, "placement": placement, "amount": amount})
    cp["price"] = calculate_pizza_price(cp)
    emit(result, {
        "type": "layer_added",
        "category": "topping",
        "asset_path": topping_asset(topping, placement, amount),
        "label": topping_name,
        "pizza_price": cp["price"],
        **order_totals_payload(order),
    })
    return result''',
        "positioning": "Your code owns the flow. The model only fills in the words.",
        "features": [
            {"label": "You watch the pizza build itself",
             "body": "Every size, crust, sauce, and topping you say lands on the "
                     "pizza on screen, with live pricing."},
            {"label": "The flow is a state machine",
             "body": "The order moves through defined steps in order. The model "
                     "cannot skip a step or invent one, because your code owns the transitions."},
            {"label": "Only the right tools at each step",
             "body": "At every step the agent sees only the tools that step allows, "
                     "so the conversation stays on track."},
        ],
        "channel": "voice",
        "group": "AI agents at work",
        "live": True,
        "hosted_ui": True,
        "thumb": "🍕",
        "external_url": None,
        "say_this": "large, pepperoni, extra cheese",
        "code_answers": "add_topping() → rendered",
    },
    {
        "key": "coffee_shop",
        "title": "Coffee Shop",
        "tagline": "Order a latte and a pastry by voice. The ticket fills in "
                   "as you talk, and every tool call shows what the code decided.",
        "route": "/agents/coffee_shop",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/coffee-shop",
        "video": False,
        "voice": "",
        "loc": _loc("coffee_shop/agent.py", "coffee_shop/catalog.py",
                    "coffee_shop/state.py"),
        "tool_count": 7,
        "agent_factory": _coffee_shop_factory,
        "snippet": '''def find_item(text):
    """Resolve speech to an item. Returns (item, confidence)."""
    ...
    # A written off-menu answer beats a guess: "iced coffee" must not
    # partial-match Drip Coffee.
    if off_menu(text):
        return None, "off_menu"
    ...
    if len(contains) == 1:
        # "pumpkin spice latte" contains "latte". Two words the item name
        # does not account for means confirm, never assume.
        extra = {w for w in q.split() if len(w) > 2} - name_words - _SIZE_WORDS
        if len(extra) >= 2:
            return contains[0], "fuzzy"
        return contains[0], "partial"''',
        "positioning": "Nothing is on the ticket until a tool puts it there. "
                       "The model takes the order, your code decides what it is.",
        "features": [
            {"label": "A ticket that only code can write",
             "body": "Items, sizes, prices and the order number come back from "
                     "tools. The model cannot confirm what it never recorded."},
            {"label": "Off-menu asks get a real answer",
             "body": "A written table handles the americano or the bagel the shop "
                     "does not stock, and offers the nearest thing it does."},
            {"label": "Confident-wrong matches are caught",
             "body": "\"Pumpkin spice latte\" is not a Latte. A partial match with "
                     "extra words is downgraded to a question, not a charge."},
        ],
        "channel": "voice",
        "group": "AI agents at work",
        "live": True,
        "hosted_ui": True,
        "thumb": "☕",
        "external_url": _ext("coffee_shop", "https://coffee-shop.signalwire.io"),
        "say_this": "a large latte and an almond croissant",
        "code_answers": "add_to_order() → ticket updated",
    },
    {
        "key": "bobbys",
        "title": "Bobby's Table",
        "tagline": "Book, change, or cancel a dinner reservation by voice. The "
                   "host dashboard updates the moment you confirm.",
        "route": "/agents/bobbys",
        "template": "bobbys.html",
        "source_repo": "https://github.com/signalwire-demos/bobbystable",
        "video": True,
        "voice": "elevenlabs.adam",
        "loc": _loc("bobbys/agent.py"),
        "tool_count": 13,
        "agent_factory": _bobbys_factory,
        "snippet": '''confirmation_number = self.generate_confirmation_number()
reservation = {
    "id": confirmation_number,
    "name": pending["name"],
    "party_size": pending["party_size"],
    "date": pending["date"],
    "time": pending["time"],
    "phone": pending["phone"],
    "special_requests": pending.get("special_requests", ""),
    "created_at": datetime.utcnow().isoformat(),
    "status": "confirmed"
}
self.book_slot(pending["date"], pending["time"], confirmation_number)
self.reservations[confirmation_number] = reservation
result.swml_user_event({
    "type": "reservation_confirmed",
    "reservation": reservation
})''',
        "positioning": "Every action the AI requests is checked by code before it happens.",
        "features": [
            {"label": "Real bookings, updated live",
             "body": "Book, change, or cancel by voice and the host dashboard "
                     "updates the moment the code commits it."},
            {"label": "Code commits, the model only asks",
             "body": "Every reservation is validated and written by deterministic "
                     "code. The model requests the action, the platform performs it."},
            {"label": "A data layer the model never sees",
             "body": "Confirmation numbers and the reservation book live in your "
                     "code, outside the model's context."},
        ],
        "channel": "voice",
        "group": "AI agents at work",
        "live": True,
        "hosted_ui": True,
        "thumb": "🍽️",
        "external_url": None,
        "say_this": "a table for four at eight",
        "code_answers": "create_reservation()",
    },
    {
        "key": "afterhours",
        "title": "AfterHours HVAC",
        "tagline": "Report a broken furnace at 2 AM. The intake ticket assembles "
                   "itself on screen while you talk.",
        "route": "/agents/afterhours",
        "template": "afterhours.html",
        "source_repo": "https://github.com/signalwire-demos/afterhours",
        "video": True,
        "voice": "elevenlabs.adam",
        "loc": _loc("afterhours/agent.py"),
        "tool_count": 5,
        "agent_factory": _afterhours_factory,
        "snippet": '''@self.tool(name="set_urgency", parameters={...})
def set_urgency(args, raw_data):
    # An emergency pages the on-call tech overnight: the caller decides.
    if (args["is_emergency"] and not args["confirmed_by_caller"]
            and not args.get("gas_smell")):
        return SwaigFunctionResult(
            "Ask the caller directly before recording this.")
    target = "emergency_intake" if args["is_emergency"] else "service_request"
    return (SwaigFunctionResult(response)
            .swml_change_context(target)
            .update_global_data(global_data))''',
        "positioning": "Code decides who gets paged at 2 AM: the caller confirms "
                       "the emergency, then a gather asks each field once.",
        "features": [
            {"label": "The caller calls the emergency",
             "body": "set_urgency refuses an unconfirmed emergency, so a model's "
                     "guess never pages the on-call tech. Gas skips the question."},
            {"label": "Asked once, in order",
             "body": "Intake runs as gather_info: one question at a time, every "
                     "other tool switched off, nothing re-asked."},
            {"label": "A ticket, not a transcript",
             "body": "The moment you confirm, a structured request lands on the "
                     "dispatch board beside the call."},
        ],
        "channel": "video",
        "group": "Real-world integrations",
        "live": True,
        "hosted_ui": True,
        "thumb": "🔧",
        "external_url": None,
        "say_this": "my furnace died, it is 2 AM",
        "code_answers": "set_urgency()",
    },
    {
        "key": "utility",
        "title": "Volt Electric",
        "tagline": "Check a balance, pay a bill, or report an outage against a "
                   "PIN-gated account system.",
        "route": "/agents/utility",
        "template": "utility.html",
        "source_repo": "https://github.com/signalwire-demos/utility",
        "video": False,
        "voice": "azure.en-US-AvaNeural",
        "loc": _loc("utility/agent.py"),
        "tool_count": 14,
        "agent_factory": _utility_factory,
        "snippet": '''@self.tool(
    name="validate_pin",
    description="Check the caller's PIN against the account on file",
    parameters={"type": "object", "properties": {
        "pin": {"type": "string"}}, "required": ["pin"]})
def validate_pin(args, raw_data):
    ok = mock_utility.check_pin(account_number, args["pin"])
    # The model asks for the PIN. Code decides whether it is right.
    return SwaigFunctionResult("Verified." if ok else "That PIN does not match.")''',
        "positioning": "The model asks for a PIN. Code decides whether it is "
                       "right, and nothing opens until it is.",
        "features": [
            {"label": "Identity before data",
             "body": "Balance, payments, and usage stay locked behind a PIN "
                     "check the step machine will not skip."},
            {"label": "Payments are governed flows",
             "body": "A payment is a tool call your code validates and commits. "
                     "The model never touches the ledger."},
            {"label": "One agent, seven intents",
             "body": "Billing, outages, and start, stop, or move service all "
                     "route through one governed state machine."},
        ],
        "channel": "voice",
        "group": "Real-world integrations",
        "live": True,
        "hosted_ui": True,
        "thumb": "⚡",
        "external_url": None,
        "say_this": "what is my balance?",
        "code_answers": "validate_pin() → gated",
    },
    {
        "key": "blackjack",
        "title": "Blackjack",
        "tagline": "Play blackjack against a video dealer. Cards hit the felt "
                   "the moment you call them.",
        "route": "/agents/blackjack",
        "template": "blackjack.html",
        "source_repo": "https://github.com/signalwire-demos/blackjack",
        "video": True,
        "voice": "elevenlabs.adam",
        "loc": _loc("blackjack/agent.py"),
        "tool_count": 6,
        "agent_factory": _blackjack_factory,
        "snippet": '''@self.tool(
    name="hit",
    wait_file="/static/blackjack/hit.mp3",
    description="Deal the player one more card",
    parameters={"type": "object", "properties": {}})
def hit(args, raw_data):
    card = deck.pop()
    hand.append(card)
    result.swml_user_event({"type": "player_hit", "card": card,
                            "hand": hand, "total": hand_value(hand)})
    return result''',
        "positioning": "The deck, the chips, and the payouts live in structured "
                       "call state the model can request but never rewrite.",
        "features": [
            {"label": "A dealer you can see",
             "body": "Sigmond deals over live video in your browser, switching "
                     "between idle and talking as the hand plays out."},
            {"label": "Every move is a governed tool",
             "body": "Hit, stand, and double down are tool calls your code "
                     "validates against the table state before a card turns."},
            {"label": "House rules run in code",
             "body": "Dealer play, busts, and payouts are deterministic. The "
                     "model narrates the game; it cannot bend it."},
        ],
        "channel": "video",
        "group": "Video avatars",
        "live": True,
        "hosted_ui": True,
        "thumb": "🃏",
        "external_url": None,
        "say_this": "hit me",
        "code_answers": "hit() → card dealt by code",
    },
    {
        "key": "chess",
        "title": "Chess",
        "tagline": "Play chess against Sigmond on video. Say your move or "
                   "click the board; the engine answers on both.",
        "route": "/agents/chess",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/chess",
        "video": True,
        "voice": "elevenlabs.adam",
        "loc": _loc("chess/agent.py", "chess/game.py", "chess/engine.py",
                    "chess/state.py", "chess/leaderboard.py", "chess/gifs.py",
                    "chess/chessgif.py", "chess/nudge.py"),
        "tool_count": 9,
        "agent_factory": _chess_factory,
        "snippet": '''def resolve_spoken(board, text):
    """Match spoken English against the board's own legal moves."""
    ...
    cands = []
    for mv in board.legal_moves:
        if dest is not None and mv.to_square != dest:
            continue
        if mover is not None and board.piece_at(mv.from_square).piece_type != mover:
            continue
        if cap and not board.is_capture(mv):
            continue
        cands.append(mv)
    if len(cands) == 1:
        return cands[0], []
    return None, cands   # two fits: ask the player, never guess''',
        "positioning": "The board lives in code. The model hears the move; "
                       "the rules decide if it happened.",
        "features": [
            {"label": "Voice and clicks, one game",
             "body": "Say \"knight takes f6\" or click the piece across. Both land on the "
                     "same server-side board, and Sigmond narrates either one."},
            {"label": "Spoken moves checked against legal ones",
             "body": "Your words are matched to the moves the position allows. "
                     "If they fit two, Sigmond asks which instead of picking."},
            {"label": "A real engine plays back",
             "body": "Stockfish chooses Sigmond's reply at the level you set, "
                     "and the result goes on a shared leaderboard."},
        ],
        "channel": "video",
        "group": "Video avatars",
        "live": True,
        "hosted_ui": True,
        "thumb": "♞",
        "external_url": _ext("chess", "https://chess.signalwire.io"),
        "say_this": "pawn to e4",
        "code_answers": "make_move() → legal move, engine replies",
    },
    {
        "key": "santa",
        "title": "Santa's Hotline",
        "tagline": "A seasonal video Santa that takes wish lists over a live call.",
        "route": "/agents/santa",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/santa",
        "video": True,
        "voice": "",
        "loc": _loc("santa/agent.py"),
        "tool_count": 4,
        "agent_factory": _santa_factory,
        "snippet": "",
        "positioning": "A seasonal video avatar with real API integrations behind it.",
        "features": [
            {"label": "Video Santa, live wish lists",
             "body": "Kids talk to a video Santa while structured wish lists land for the parents."},
            {"label": "Gift search with a safe fallback",
             "body": "Santa searches real products when a key is set, and uses a built-in catalog when it is not."},
        ],
        "channel": "video",
        "group": "Video avatars",
        "live": True,
        "hosted_ui": True,
        "thumb": "🎅",
        "external_url": _ext("santa", "https://santa.signalwire.io"),
        "say_this": "I have been good this year",
        "code_answers": "check_nice_list()",
    },
    {
        "key": "pathfinder",
        "title": "Pathfinder",
        "tagline": "A silent agent that dials into a phone tree and navigates "
                   "it to a human, pressing digits it never chose itself.",
        "route": "/agents/pathfinder",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/pathfinder",
        "video": False,
        "voice": "rime.spore",
        "loc": _loc("pathfinder/agent.py", "pathfinder/tools.py",
                    "pathfinder/nav_engine.py", "pathfinder/goal_spec.py",
                    "pathfinder/verbal_policy.py", "pathfinder/ids.py"),
        "tool_count": 9,
        "agent_factory": _pathfinder_factory,
        "snippet": '''# The model reports what it heard. It never picks.
@agent.tool(name="menu_complete", ...)
def menu_complete(args, raw_data):
    options = parse_options(args["heard_options"])
    move = next_move(options, goal, nav)   # pure scorer, no model
    return (FunctionResult(response="Option pressed. Keep listening silently.")
            .update_global_data({"nav": record_press(nav, move)})
            .execute_swml(_send_digits_swml(pace_digits(move.digits))))''',
        "positioning": "The model's only job is classifying audio. Which digit "
                       "serves the goal is decided by a pure scorer in code, so "
                       "the navigator works on trees nobody scripted for it.",
        "features": [
            {"label": "An agent that cannot speak",
             "body": "The conscience param binds spoken output to the empty "
                     "string, barge and fillers are off, and re-prompts are "
                     "disabled. Every audible thing on the call is a platform "
                     "action code emitted."},
            {"label": "The goal is data, not prompt text",
             "body": "Target keywords, depth and press budgets, and the field "
                     "vault all live in global_data, so retargeting the "
                     "navigator never means editing a prompt."},
            {"label": "One step, no way to wander",
             "body": "There is a single step and no next_step tool. The model "
                     "literally has no move available except reporting what it "
                     "heard."},
        ],
        "channel": "voice",
        "group": "Real-world integrations",
        "live": True,
        "hosted_ui": True,
        # Not dialable from a browser, unlike every other demo: a run is two
        # machines on one call, and a visitor leg would be a third party in the
        # middle of it. The page starts runs through POST /api/pathfinder/run
        # instead, so /api/token/pathfinder must stay closed.
        "provisionable": False,
        "thumb": "🧭",
        "external_url": None,
        "say_this": "nothing at all. The navigator listens and presses digits",
        "code_answers": "next_move() → press_digit()",
    },
    {
        "key": "pathfinder_ivr",
        "title": "Pathfinder's phone tree",
        "tagline": "The scripted phone system Pathfinder navigates. Not a "
                   "standalone experience.",
        "route": "/agents/pathfinder_ivr",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/pathfinder",
        "video": False,
        "voice": "azure.en-US-AvaNeural",
        "loc": _loc("pathfinder_ivr/agent.py", "pathfinder/trees.py"),
        "tool_count": 1,
        "agent_factory": _pathfinder_ivr_factory,
        "snippet": "",
        "positioning": "A fair test needs a tree the navigator has never seen. "
                       "This one routes by dict lookup, so the fixture cannot "
                       "improvise its way into helping.",
        "features": [
            {"label": "The map is never shared",
             "body": "Menus, digits, and depth live only on this side. The "
                     "navigator is given a goal, not a tree."},
            {"label": "Hidden by design",
             "body": "Excluded from the rail and the overview; it exists only "
                     "so a Pathfinder run has something to navigate."},
        ],
        "channel": "voice",
        "group": "Real-world integrations",
        "live": True,
        "hidden": True,
        "thumb": "☎",
        "external_url": None,
        "say_this": "nothing. This agent reads menus to another machine",
        "code_answers": "caller_pressed() → dict lookup",
    },
    {
        "key": "qa_caller",
        "title": "Live QA caller",
        "tagline": "The internal AI caller that phones each demo on-net and "
                   "grades the call. Not a standalone experience.",
        "route": "/agents/qa_caller",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/example",
        "video": False,
        "voice": "rime.spore",
        "loc": _loc("qa_caller/agent.py", "qa_caller/runlog.py"),
        "tool_count": 2,
        "agent_factory": _qa_caller_factory,
        "snippet": "",
        "positioning": "A demo that is only ever tested by a person dialing "
                       "it is tested rarely. This caller exercises the real "
                       "platform speech and model loop on every demo.",
        "features": [
            {"label": "A scripted persona per demo",
             "body": "Scenarios live in qa/live/scenarios.json and are stored "
                     "per job, so the caller is retargeted with data, not "
                     "prompt edits."},
            {"label": "Hidden and admin only",
             "body": "Excluded from the rail and the overview, never mintable "
                     "by a visitor, and started only through the admin QA "
                     "API on the house space."},
        ],
        "channel": "voice",
        "group": "AI agents at work",
        "live": True,
        "hidden": True,
        # Outbound-only, like pathfinder: a visitor leg would be a third party
        # on a call between two machines. /api/token/qa_caller stays closed.
        "provisionable": False,
        "thumb": "🧪",
        "external_url": None,
        "say_this": "nothing. This agent calls the other demos",
        "code_answers": "post_prompt → graded JSON",
    },
    {
        "key": "cabby",
        "title": "Cabby",
        "tagline": "An AI taxi dispatcher that books rides and texts confirmations.",
        "route": "/agents/cabby",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/cabby",
        "video": False,
        "voice": "azure.en-US-CoraMultilingualNeural",
        "loc": _loc("cabby/agent.py", "cabby/database.py"),
        "tool_count": 7,
        "agent_factory": _cabby_factory,
        "snippet": '''@self.tool(
    name="calculate_fare",
    description="Calculate the fare estimate using the pickup and "
                 "destination already stored in booking_state.",
    parameters={"type": "object", "properties": {}, "required": []})
def calculate_fare(args, raw_data):
    route = self.maps.compute_route(pickup["lat"], pickup["lng"],
                                     destination["lat"], destination["lng"])
    fare = max(BASE_FARE + distance_miles * PER_MILE_RATE
               + duration_min * PER_MINUTE_RATE, MINIMUM_FARE)
    result = SwaigFunctionResult(f"The estimated fare is ${fare:.2f}...")
    save_booking_state(result, booking_state, global_data)
    return result''',
        "positioning": "Real Google Places and Routes data prices every trip; "
                       "the model only reads the number back to the caller.",
        "features": [
            {"label": "A state machine, not free-form booking",
             "body": "Greeting, pickup, destination, fare, and wrap-up gate which "
                     "tools are visible, so the caller is always walked through one step at a time."},
            {"label": "Real routing, not a guess",
             "body": "Every address is geocoded and every fare is computed from real "
                     "distance and drive time via the Google Maps skill."},
            {"label": "Rebook and reverse from memory",
             "body": "Returning callers see their recent trips and can rebook or "
                     "reverse a route without repeating an address."},
        ],
        "channel": "voice",
        "group": "Booking & intake",
        "live": True,
        "hosted_ui": True,
        "thumb": "🚕",
        "external_url": None,
        "say_this": "I need a ride to the airport",
        "code_answers": "calculate_fare() → real fare",
    },
    {
        "key": "cinebot",
        "title": "Cinebot",
        "tagline": "A movie discovery avatar with a streaming style browse screen.",
        "route": "/agents/cinebot",
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/cinebot",
        "video": True,
        "voice": "elevenlabs.adam",
        "loc": _loc("cinebot/agent.py", "cinebot/tmdb_client.py"),
        "tool_count": 17,
        "agent_factory": _cinebot_factory,
        "snippet": '''@self.tool(
    name="search_movie",
    description="Search for movies by title",
    parameters={"type": "object", "properties": {
        "query": {"type": "string"}}, "required": ["query"]})
def search_movie(args, raw_data):
    if not self.tmdb:
        return tmdb_unavailable
    results = self.tmdb.search_movie(args["query"])
    result = SwaigFunctionResult(f"Found {len(results['results'])} movies...")
    result.swml_user_event({"type": "movie_search_results", "data": results})
    result.swml_change_step("browsing")
    return result''',
        "positioning": "A video avatar that drives a rich on-screen catalog while it talks.",
        "features": [
            {"label": "Conversation drives the screen",
             "body": "Ask about a movie, actor, or TV show and TMDB lookups render posters and "
                     "details as the avatar narrates them."},
            {"label": "Graceful without a key",
             "body": "TMDB_API_KEY is optional. Unset, every lookup tool answers with a friendly "
                     "'database unavailable' message instead of crashing the call."},
            {"label": "A state machine, not free browsing",
             "body": "Greeting, browsing, and detail steps gate which tools are visible, so the "
                     "conversation always knows what it can ask for next."},
        ],
        "channel": "video",
        "group": "Video avatars",
        "live": True,
        "hosted_ui": True,
        "thumb": "🎬",
        "external_url": None,
        "say_this": "something like Blade Runner",
        "code_answers": "search_movie() → shelf",
    },
    {
        "key": "housecall",
        "title": "HouseCall",
        "tagline": "Trenton, an AI real estate assistant: qualifies the buyer, "
                   "tours listings one by one, and books the viewing.",
        "route": "/agents/housecall",
        "template": "housecall.html",
        "source_repo": "https://github.com/signalwire-demos/housecall",
        "video": False,
        "voice": "inworld.Alex:inworld-tts-1.5-max",
        "loc": _loc("housecall/agent.py", "housecall/state_store.py",
                    "housecall/mock_property_api.py"),
        "tool_count": 14,
        "agent_factory": _housecall_factory,
        "snippet": '''collect = ctx.add_step("collect_lead_profile") \\
    .set_gather_info(output_key="lead_answers",
                     completion_action="next_step") \\
    .add_gather_question("first_name", "What is your first name?") \\
    .add_gather_question("email", "What email address can we reach you at?",
                         confirm=True) \\
    .add_gather_question("budget", "What price range are you looking at?")

@self.tool(name="save_lead", description="Save the completed lead profile")
def _save_lead(args, raw_data):
    lead = create_lead(phone, first_name=first, email=email, ...)
    score = compute_lead_score(email, budget_max, timeline, ...)  # 0-100
    _change_step(result, "property_search")''',
        "positioning": "A twelve-step state machine decides what Trenton may do "
                       "next; the model only makes the conversation sound human.",
        "features": [
            {"label": "Qualifies before it sells",
             "body": "New callers answer seven gather_info questions first; "
                     "code scores the lead from budget, timeline and email."},
            {"label": "A speed tour, one listing at a time",
             "body": "search_properties finds matches and the tour step only "
                     "exposes present, next and schedule-a-viewing tools."},
            {"label": "Remembers you",
             "body": "Call again in the same browser session and Trenton greets "
                     "you by name with your upcoming viewing, no questions asked."},
        ],
        "channel": "voice",
        "group": "Booking & intake",
        "live": True,
        "thumb": "🏡",
        "external_url": None,
        "say_this": "I want a three bedroom house in Austin",
        "code_answers": "save_lead() → scored lead",
    },
    {
        "key": "penny",
        "title": "Penny, the guarded host",
        "tagline": "The Copper Pot's AI phone host from the SDK's full-guardrails "
                   "tutorial: books tables and cancels reservations only when code "
                   "says the caller may.",
        "route": "/agents/penny",
        "template": "penny.html",
        "source_repo": "https://github.com/signalwire/signalwire-python/tree/v3.5.1/"
                       "tutorial/full-guardrails-agent",
        "video": False,
        "voice": "inworld.Sarah",
        "loc": _loc("penny/agent.py", "penny/workflow.py", "penny/handlers.py",
                    "penny/reservations.py"),
        # 14 tools the model can be offered, plus the hangup_hook that
        # on_call_end registers (never offered to the model).
        "tool_count": 15,
        "agent_factory": _penny_factory,
        "snippet": '''def scoped(step, text, tools, history="default"):
    """Give a step its task, its tools, and no way to leave on its own."""
    return (step.set_text(text)
            .set_functions(tools)
            .set_valid_steps([])
            .set_valid_contexts([])
            .set_history(history))

@guarded
def confirm_booking(self, args, raw_data):
    booking = self.store.confirm(call_id, args.get("revision"))
    return (FunctionResult(tool_result=f"Confirmed: {booking.spoken()}.",
                           tool_prompt="Read the confirmation code slowly.")
            .swml_change_step("booked"))''',
        "positioning": "The model cannot navigate, invent a table or cancel on "
                       "its own say-so: every step change is a tool handler "
                       "that checked the reservation book first.",
        "features": [
            {"label": "Code moves the call",
             "body": "Every step has valid_steps and valid_contexts set to "
                     "nothing, so only a handler that checked the book can "
                     "change the step."},
            {"label": "A verification gate",
             "body": "Nothing about a reservation is said until code and last "
                     "name match; the third miss locks lookups for the call. "
                     "Try code K7QP4M, last name Rivera."},
            {"label": "Agree to a revision, not a vibe",
             "body": "Holds and cancellations carry a revision number, and "
                     "confirm only commits the exact proposal the caller "
                     "heard read back."},
        ],
        "channel": "voice",
        "group": "Booking & intake",
        "live": True,
        "thumb": "🍲",
        "external_url": None,
        "say_this": "A table for four on Saturday at seven, please",
        "code_answers": "confirm_booking(revision) → booked",
    },
    {
        "key": "assistant_live",
        "title": "Call the assistant",
        "tagline": "The real, callable assistant behind the Personal Assistant "
                   "and Veronica pages. Book a slot, leave a message, or "
                   "schedule a callback, live SWAIG tools, in memory.",
        "route": "/agents/assistant_live",
        "template": "assistant_live.html",
        "source_repo": "https://github.com/signalwire-demos/personal-assistant",
        "video": False,
        "voice": "elevenlabs.adam",
        "loc": _loc("assistant_live/agent.py"),
        "tool_count": 4,
        "agent_factory": _assistant_live_factory,
        "snippet": '''@self.tool(
    name="book_appointment",
    description="Book an open appointment slot for the caller.",
    parameters={"type": "object", "properties": {
        "day": {"type": "string"}, "time": {"type": "string"},
        "caller_name": {"type": "string"}},
        "required": ["day", "time", "caller_name"]})
def book_appointment(args, raw_data):
    slots.remove(slot)
    self.bookings.append(booking)
    result.swml_user_event({"type": "appointment_booked", "booking": booking})
    return result''',
        "positioning": "One shared agent, real tools, in-memory state, the "
                       "same governance model as every other demo here.",
        "features": [
            {"label": "A real call, not a script",
             "body": "Press call and you are talking to a live SignalWire "
                     "agent with real SWAIG tools, not a scripted replay."},
            {"label": "Four governed tools",
             "body": "Check availability, book a slot, take a message, or "
                     "schedule a callback, each one a real tool call the "
                     "console renders as it happens."},
            {"label": "Backs two pages",
             "body": "This one agent answers the click-to-call button on "
                     "both the Personal Assistant and Veronica pages."},
        ],
        "channel": "voice",
        "group": "Booking & intake",
        "live": True,
        "thumb": "☎️",
        "external_url": None,
        "say_this": "book me for tomorrow at ten",
        "code_answers": "book_appointment() → booked",
    },
    {
        "key": "insurance_claims",
        "title": "Auto claim intake",
        "tagline": "Report an accident to Riley by chat or by voice and watch "
                   "your claim card fill in as you answer.",
        "route": "/agents/insurance_claims",
        "template": None,
        "source_repo": "https://github.com/signalwire/signalwire-python/tree/v3.5.1/signalwire/ai_chat",
        "video": False,
        "voice": "elevenlabs.adam",
        "loc": _loc("insurance_claims/agent.py", "insurance_claims/claim.py",
                    "insurance_claims/hub.py", "insurance_claims/legs.py",
                    "../routes/insurance_api.py"),
        "tool_count": 2,
        "agent_factory": _insurance_claims_factory,
        "snippet": "",
        "positioning": "Code decides the questions, validates each answer and "
                       "files the claim, so the agent cannot skip a step or "
                       "invent a claim number.",
        "features": [
            {"label": "Chat to voice and back",
             "body": "Press the call button mid-claim and Riley picks up "
                     "with every answer so far, then hands the claim back "
                     "to text when the call ends."},
            {"label": "A live claim card",
             "body": "The card beside the chat fills in from the claim "
                     "state held in code, never from what the model says."},
            {"label": "Safety first",
             "body": "An answer that someone is not safe raises a 911 "
                     "alert, set by a rule in code rather than the prompt."},
        ],
        "channel": "voice+chat",
        "group": "AI agents at work",
        "live": True,
        "hosted_ui": True,
        "thumb": "🚗",
        "external_url": None,
        "say_this": "I got rear-ended and I need to file a claim",
        "code_answers": "record_claim_detail() → next question; file_claim() → HP-251110-4821",
    },
    {
        "key": "assistant",
        "title": "Personal Assistant",
        "tagline": "One agent, two personas: receptionist for callers, assistant for the owner.",
        "route": "/experiences/assistant",
        "template": "assistant.html",
        "spotlight": True,
        "source_repo": "https://github.com/signalwire-demos/personal-assistant",
        "video": False,
        "voice": "",
        "loc": 0,
        "tool_count": 28,
        "agent_factory": None,
        "snippet": "",
        "positioning": "A phone number match in code decides who the agent works for on every call.",
        "features": [
            {"label": "Dual persona in code",
             "body": "Caller ID is matched against the owner number. The prompt and tool list change before the greeting."},
            {"label": "28 governed tools",
             "body": "Calendar, Gmail, contacts, messages, and FAQ search. The playbook below shows the key tools; owner-only ones are stripped from customer calls."},
            {"label": "Multi-tenant by design",
             "body": "One process serves many businesses. The dialed number selects whose data loads."},
        ],
        "tools": [
            {"name": "check_business_hours", "description": "Is the business open right now, from per-tenant hours in the database."},
            {"name": "get_services", "description": "Services and pricing loaded for the dialed business."},
            {"name": "search_faqs", "description": "Keyword-scored FAQ search over the tenant's own entries."},
            {"name": "check_calendar_availability", "description": "Open slots for a date, read from the owner's live Google Calendar."},
            {"name": "get_appointment_types", "description": "Appointment types with duration and pricing for the dialed business."},
            {"name": "book_appointment",
             "description": "Creates the Google Calendar event. Gates on connection state and identified-caller data.",
             "source": (
                 "if not google_auth.is_connected(user_id):\n"
                 "    if is_owner:\n"
                 "        return SwaigFunctionResult(\"...calendar system isn't connected...\")\n"
                 "    else:\n"
                 "        return SwaigFunctionResult(\"...have someone call you back?\")\n"
                 "...\n"
                 "if caller_identified:\n"
                 "    if not attendee_name:\n"
                 "        attendee_name = global_data.get(\"caller_name\", \"\")")},
            {"name": "update_appointment", "description": "Owner only: move or retitle a calendar event."},
            {"name": "cancel_appointment", "description": "Cancel a calendar event by id."},
            {"name": "save_message", "description": "Take a message for the owner: name, number, message, urgency."},
            {"name": "transfer_to_owner", "description": "Live-transfer the call to the owner's phone."},
            {"name": "send_email", "description": "Send through Gmail. Owner mode requires a contact search first."},
            {"name": "get_recent_emails", "description": "Owner only: recent inbox messages."},
            {"name": "read_email", "description": "Owner only: read a specific email aloud."},
            {"name": "check_unread_emails", "description": "Owner only: unread count on greeting."},
            {"name": "get_messages", "description": "Owner only: messages customers left, filterable by status."},
            {"name": "lookup_contact", "description": "Identify the caller by phone against Google Contacts."},
        ],
        "channel": "voice",
        "group": "Booking & intake",
        "live": False,
        "thumb": "📅",
        "external_url": _ext("assistant", "https://github.com/signalwire-demos/personal-assistant"),
        "say_this": "book me for tomorrow at two",
        "code_answers": "book_appointment()",
    },
    {
        "key": "veronica",
        "title": "Veronica",
        "tagline": "A private eye persona over a fully code-routed state machine.",
        "route": "/experiences/veronica",
        "template": "veronica.html",
        "spotlight": True,
        "source_repo": "https://github.com/signalwire-demos/veronica",
        "video": False,
        "voice": "",
        "loc": 0,
        "tool_count": 11,
        "agent_factory": None,
        "snippet": "",
        "positioning": "The model never chooses where the call goes. Every transition is code.",
        "features": [
            {"label": "Deterministic routing",
             "body": "Eleven steps, zero LLM discretion. Each transition is a forced swml_change_step in code."},
            {"label": "Real validation gates",
             "body": "ZeroBounce, Smarty, and Postmark decide outcomes. The model only speaks the results."},
            {"label": "Watch the steps",
             "body": "Play the tour and the console badge tracks each step the code forces."},
        ],
        "tools": [
            {"name": "confirm_identity",
             "description": "Record whether the caller confirmed their identity, then route in code.",
             "source": (
                 "# Route: if candidate email exists -> email_confirm, else -> email_collection\n"
                 "candidate_email = global_data.get(\"candidate_email\")\n"
                 "if candidate_email:\n"
                 "    result.swml_change_step(\"email_confirm\")\n"
                 "else:\n"
                 "    result.swml_change_step(\"email_collection\")\n"
                 "return result")},
            {"name": "process_email_confirmation",
             "description": "Record whether the caller accepted the email on file."},
            {"name": "initiate_email_collection",
             "description": "Bridge step: pick the collection method for this line type."},
            {"name": "submit_spelled_email",
             "description": "Rebuild a voice-spelled email, with retry and give-up logic in code.",
             "source": (
                 "if not re.match(r\"^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$\", email):\n"
                 "    state[\"spelling_attempts\"] = state.get(\"spelling_attempts\", 0) + 1\n"
                 "    save_call_state(call_id, state)\n"
                 "    if state[\"spelling_attempts\"] >= 3:\n"
                 "        state[\"follow_up_required\"] = True\n"
                 "        state[\"follow_up_reason\"] = \"email_not_captured\"\n"
                 "        result.swml_change_step(\"wrap_up\")\n"
                 "        return result")},
            {"name": "validate_email",
             "description": "ZeroBounce verdict branches the call deterministically.",
             "source": (
                 "if zb[\"is_valid\"]:\n"
                 "    result = SwaigFunctionResult(\"Email checks out.\")\n"
                 "    result.update_global_data({**global_data,\n"
                 "        \"candidate_email\": email, \"working_email\": email})\n"
                 "    result.swml_change_step(\"email_send_consent\")\n"
                 "    return result\n"
                 "if not zb[\"is_invalid\"]:\n"
                 "    # Unknown or catch-all: proceed but flag for post-call re-check\n"
                 "    state[\"follow_up_required\"] = True")},
            {"name": "process_email_consent",
             "description": "A hard consent gate. Only a yes fires the Postmark send."},
            {"name": "process_sms_consent",
             "description": "Record SMS consent before any tokenized link goes out."},
            {"name": "process_address_confirmation",
             "description": "Confirm the address on file before touching it."},
            {"name": "submit_address",
             "description": "Rebuild a spoken street address for validation."},
            {"name": "validate_address",
             "description": "Smarty and geocoding validate the address, not the model."},
            {"name": "schedule_followup",
             "description": "When data cannot be captured, code schedules a human follow-up."},
        ],
        "channel": "voice",
        "group": "Booking & intake",
        "live": False,
        "thumb": "📨",
        "external_url": _ext("veronica", "https://github.com/signalwire-demos/veronica"),
        "say_this": "it is J R I V E R A at gmail",
        "code_answers": "validate_email() → routed",
    },
    {
        "key": "workshop",
        # M13: the workshop is now the site landing page ("/"), so its old
        # gallery spotlight is hidden -- kept only so stale deep links to
        # /experiences/workshop 404 gracefully instead of vanishing outright.
        "hidden": True,
        "title": "SDK Workshop",
        "tagline": "The same tiny agent in ten SDK languages, three tool methods, one hour.",
        "route": None,
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/workshop",
        "video": False,
        "voice": "",
        "loc": 0,
        "tool_count": 3,
        "agent_factory": None,
        "snippet": "",
        "positioning": "Everything in this gallery runs on the SDK this workshop teaches.",
        "features": [
            {"label": "Three ways to add a tool",
             "body": "A one-line built-in skill, a custom handler, and a declarative DataMap that needs no server."},
            {"label": "Ten languages, one pattern",
             "body": "Python leads, TypeScript closes, and eight more ports prove the pattern travels."},
            {"label": "Launch the hosted workshop",
             "body": "This link opens the hosted workshop where you build and call your own agent."},
        ],
        "channel": "voice",
        "group": LEARN_GROUP,
        "live": False,
        "thumb": "🛠️",
        "external_url": _ext("workshop", "https://tryit.signalwire.com"),
        "say_this": "what is the weather in Chicago?",
        "code_answers": "DataMap → serverless",
    },
    {
        "key": "postpromptviewer",
        "title": "Post-Prompt Viewer",
        "tagline": "Paste any agent's post_prompt_data and see the "
                   "conversation, tool calls, and state flow visualized.",
        "route": None,
        "template": None,
        "source_repo": "https://github.com/signalwire-demos/postpromptviewer",
        "video": False,
        "voice": "",
        "loc": 0,
        "tool_count": 0,
        "agent_factory": None,
        "snippet": "",
        "positioning": "Every call ends with structured post-prompt data, "
                       "the receipt the platform hands your code.",
        "features": [
            {"label": "Paste any transcript",
             "body": "Drop in post_prompt_data from any agent and see it "
                     "rendered instead of dumped as raw JSON."},
            {"label": "Tool calls, in order",
             "body": "Every SWAIG call and its arguments line up against the "
                     "conversation that triggered it."},
        ],
        "channel": "voice",
        "group": LEARN_GROUP,
        "live": False,
        "external_frame": True,
        "thumb": "🧾",
        "external_url": _ext("postpromptviewer",
                             "https://postpromptviewer.signalwire.io"),
        "say_this": "paste your post_prompt_data",
        "code_answers": "post_prompt_data → visualized",
    },
]


RAIL_GROUP_ORDER = [
    "AI agents at work",
    "Video avatars",
    "Real-world integrations",
    "Booking & intake",
    LEARN_GROUP,
]

# The side menu's first section: where a visitor learns to build rather than
# watches a demo. /api/nav lifts LEARN_GROUP to the top of the menu and frames
# its registry members (the Post-Prompt Viewer) with these two rows, which are
# not demos: the workshop is the site landing page, and the recipes live on
# signalwire.com (opened in a new tab).
LEARN_LEAD = {"key": "workshop", "title": "SignalWire SDK Workshop", "thumb": "🎓",
              "href": "/"}
LEARN_TAIL = [
    {"key": "recipes", "title": "SignalWire Recipes", "thumb": "📚",
     "href": "https://signalwire.com/developers/demos/", "external": True},
]


def rail_groups() -> list[dict]:
    """Experiences grouped for the left rail, in display order.
    Groups with no members are omitted. Order within a group follows
    EXPERIENCES order, except concierge is pinned first in its group.
    Entries flagged `hidden` (internal-only agents like sidecar_customer)
    never appear here or in the overview index, and neither do demos an
    admin has switched off on the Fleet page (experiences/demo_toggles.py)."""
    from experiences.demo_toggles import disabled_keys
    off = disabled_keys()
    visible = [e for e in EXPERIENCES if not e.get("hidden") and e["key"] not in off]
    out = []
    for gname in RAIL_GROUP_ORDER:
        items = [e for e in visible if e.get("group") == gname]
        items.sort(key=lambda e: (e["key"] != "concierge",))
        if items:
            out.append({"group": gname, "items": items})
    # any experience with an unknown/missing group lands in a trailing bucket
    known = {e["key"] for g in out for e in g["items"]}
    rest = [e for e in visible if e["key"] not in known]
    if rest:
        out.append({"group": "More demos", "items": rest})
    return out


def get(key: str):
    for entry in EXPERIENCES:
        if entry["key"] == key:
            return entry
    return None
