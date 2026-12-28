"""Coffee Shop: a voice barista with a live order ticket (Showcase port).

Ported from signalwire-demos/coffee-shop app.py, reviewed at 4ec9916. The
prompt, the seven tools and their spoken replies are upstream's; catalog.py
(off-menu table, confident-match downgrade, donation tiers) and state.py
(per-call order state) come across nearly verbatim.

Showcase adaptations:
  * ShowcaseAgentMixin (call cap, shared formatting/brand guardrails, tool
    instrumentation) and record_call_start() in on_swml_request.
  * Tools are registered on the instance (@self.tool, as ginos/bobbys do)
    rather than with the class-level @AgentBase.tool decorator: the mixin's
    instrumentation wraps handlers, which the class decorator's typed
    dispatch does not survive (see experiences/riverside/hosting.py).
  * The post-prompt goes to tryit's shared sink (app.py), so upstream's
    on_summary (which only printed anomaly lines) is not carried over;
    the state route still reports anomalies from the tool history.
  * Upstream's /get_token, handler registration, /api/catalog and cache
    middleware are replaced by /api/token/coffee_shop and
    /api/experiences/coffee_shop/state (routes/experience_api.py).

donate() is upstream's, unchanged: it validates a $10/$20/$30 tier and adds a
line to this call's in-memory ticket. There is no pay verb, no payment
gateway and no card collection anywhere in the demo; no money moves.
"""
import time

from signalwire import AgentBase
from signalwire.core.function_result import SwaigFunctionResult as FunctionResult

from experiences.common import ShowcaseAgentMixin
from experiences.coffee_shop import catalog, state

_ITEM_ENUM = ["Drip Coffee", "Latte", "Cappuccino", "Cold Brew", "Chai Latte",
              "Blueberry Muffin", "Almond Croissant", "Cinnamon Roll",
              "Cat Paw Cookie", "Water"]

# Shown in the UI so the page describes this specific demo, and so the
# capability strip lists exactly the tools the agent was given.
SHOP = {"name": "coffee-shop",
        "tagline": "Coffee, pastries and a live order ticket on 5th and Main"}
TOOLS = {
    "get_name": "Record the caller's first name for the ticket.",
    "get_menu": "List what is on the board with prices.",
    "add_to_order": "Add an item. Drinks are priced by size, so pass size for drinks; pass quantity for more than one.",
    "remove_from_order": "Remove an item.",
    "review_order": "Read back the order.",
    "place_order": "Finalise and give the pickup time.",
    "donate": "Add a $10, $20 or $30 donation for cat food and litter.",
}

# The id state.call_id_of() falls back to when a request carries no call id.
# Only a local tool test lands there; the state route never serves it, so no
# visitor can read that shared bucket.
_SHARED_FALLBACK_ID = state.call_id_of(None)


def _ms(t0):
    return round((time.perf_counter() - t0) * 1000, 1)


class CoffeeShopAgent(ShowcaseAgentMixin, AgentBase):
    """The barista on 5th and Main."""

    def __init__(self):
        super().__init__(
            name="coffee_shop",
            route="/agents/coffee_shop",
        )
        self.set_post_prompt("Summarise the call in two sentences: what the caller ordered, anything you could not do, and how it ended.")
        # If the AI session ends with the call still up, nothing hangs it up
        # and the caller sits on an open line.
        self.add_post_ai_verb("hangup", {})

        self.prompt_add_section("Role", body="Coffee, pastries and a live order ticket on 5th and Main")
        self.prompt_add_section("Rules", body="Use your tools before stating facts. Keep replies short and spoken-friendly.")
        self.prompt_add_section("Conversation", body="Open by greeting them and asking whether they already know what they would like or would rather hear what is available. Do not read the menu unless they ask for it or seem unsure. Ask one question at a time and wait for the answer. Always deal with what the caller just asked for before asking anything of your own, and never ask the same question twice in a row. You only need their name to finish the order, so ask for it when they say that is everything -- not at the start.")
        self.prompt_add_section("Tools are the only way to act", body="Your memory of the conversation is NOT the order. Nothing exists until the matching tool has run and returned. Call the tool FIRST, then say what it told you. Never confirm an item, a price, a total or an order number that did not come back from a tool in this turn. If the caller mentions three items, that is three tool calls before you confirm anything.")
        self.prompt_add_section("Never invent a value", body="Every argument you pass to a tool must be something the caller actually said. If a tool needs something you have not been told, ask for it and wait for the answer -- never guess a name, a quantity, a size or a spelling, and never carry one over from an earlier caller. Do not finalise, ring up or close out anything until the caller has said they are finished.")
        self.prompt_add_section("Using your tools", body="Do not announce that you are about to look something up, check, or fetch anything: call the tool and say the answer it returned. 'Let me get the menu' makes the caller wait for nothing. This is about not narrating -- it is never a reason to answer without calling the tool.")

        self._define_tools()
        self.showcase_setup()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    # ─────────────────────────────────────────────────────────────────────
    # Tools
    # ─────────────────────────────────────────────────────────────────────
    def _define_tools(self):

        def emit(result, call_id, tool, refused=False, args=None, t0=None):
            result.swml_user_event(state.event(
                call_id, tool, result.response, refused=refused,
                detail=dict(args or {}), ms=_ms(t0) if t0 else None))
            return result

        @self.tool(
            name="get_name",
            description="Record the caller's first name for the ticket. Use as soon as the caller gives a name, and to ask for one before finishing.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "the caller's first name"},
                },
                "required": ["name"],
            },
        )
        def get_name(args, raw_data):
            _t0 = time.perf_counter()
            call_id = state.call_id_of(raw_data)
            args = args or {}
            state.note_tool(call_id, "get_name")
            # Read the order BEFORE recording, so we can tell a first-time name
            # from a repeat and an empty order from a finished one.
            before = state.get(call_id) or {}
            had_name = (before.get("customer") or "").strip()
            has_items = bool(before.get("items"))
            state.note_name(call_id, args.get("name"))
            given_name = (args.get("name") or "").strip()
            if not given_name:
                return emit(FunctionResult("Sorry, I did not catch the name. What is it?"),
                            call_id, "get_name", True, args, _t0)
            # The reply has to fit where in the order we actually are.
            if had_name and had_name.lower() == given_name.lower():
                spoken = f"Still {given_name} on the ticket."
            elif has_items:
                spoken = (f"Thanks {given_name}, that is on the ticket. Shall I "
                          f"ring it up?")
            else:
                spoken = (f"Thanks {given_name}, I have got that on the ticket. "
                          f"What can I get you?")
            return emit(FunctionResult(spoken), call_id, "get_name", False, args, _t0)

        @self.tool(
            name="get_menu",
            description="List what is on the board with prices. Use when the caller asks what is available, or sounds unsure what they want.",
            parameters={"type": "object", "properties": {}},
        )
        def get_menu(args, raw_data):
            _t0 = time.perf_counter()
            call_id = state.call_id_of(raw_data)
            args = args or {}
            state.note_tool(call_id, "get_menu")
            # Speak a short list; put the full catalog in global_data so the
            # model can answer detail questions without reading everything aloud.
            opt_key, _opt_values = catalog.priced_option()
            note = ""
            if opt_key and any(catalog.price_row(i) for i in catalog.CATALOG):
                priced = [i for i in catalog.CATALOG if catalog.price_row(i)]
                spread = catalog.price_row(priced[0]) if priced else []
                note = (
                    f" Drinks are priced by {opt_key}: a {priced[0]['name']} is "
                    + ", ".join(f"{v} at ${p:.2f}" for v, p in spread) + "."
                )
            result = FunctionResult(
                f"We have {catalog.menu_summary()}.{note} What can I get you?"
            )
            result.update_global_data({
                "menu": [f"{i['name']}: {catalog.spoken_prices(i)}" for i in catalog.CATALOG],
                "menu_size": len(catalog.CATALOG),
            })
            return emit(result, call_id, "get_menu", False, args, _t0)

        @self.tool(
            name="add_to_order",
            description="Add an item. Drinks are priced by size, so pass size for drinks; pass quantity for more than one. Use every time the caller names something they want, once per item.",
            parameters={
                "type": "object",
                "properties": {
                    "drink": {
                        "type": "string",
                        "description": "item name from the menu",
                        "enum": list(_ITEM_ENUM),
                    },
                    "size": {
                        "type": "string",
                        "description": "small, medium or large (drinks only)",
                        "enum": ["small", "medium", "large"],
                    },
                    "quantity": {"type": "string", "description": "how many, e.g. 2"},
                },
                "required": ["drink"],
            },
        )
        def add_to_order(args, raw_data):
            _t0 = time.perf_counter()
            call_id = state.call_id_of(raw_data)
            args = args or {}
            state.note_tool(call_id, "add_to_order")
            raw_item = args.get("drink")
            item, confidence = catalog.find_item(raw_item)

            def refuse(text):
                return emit(FunctionResult(text), call_id, "add_to_order", True, args, _t0)

            # Something we do not stock but get asked for constantly. A written
            # answer beats fuzzy string distance.
            if confidence == "off_menu":
                lack, instead = catalog.off_menu(raw_item)
                if instead is not None and catalog.is_donation(instead):
                    return refuse(
                        f"We do not have {lack}, but the cookies and the water "
                        f"jug both go to {catalog.DONATION_CAUSE}. Would you like "
                        f"to donate? {catalog.donation_choices()}."
                    )
                if instead is not None:
                    return refuse(
                        f"Sorry, we do not do {lack}. The nearest thing we have "
                        f"is our {instead['name']} at "
                        f"{catalog.spoken_prices(instead)}. Would you like that?"
                    )
                return refuse(
                    f"Sorry, we do not do {lack} at all -- we are just coffee "
                    f"and pastries. We have {catalog.menu_summary()}. What can "
                    f"I get you?"
                )

            # Water is free, so there is nothing to add to the order. What we
            # ask for instead is a donation, and that is a separate tool with a
            # fixed set of amounts -- never an open ended "how much?".
            if catalog.is_donation(item):
                return emit(FunctionResult(
                    f"The water is free, help yourself. If you would like to "
                    f"chip in for {catalog.DONATION_CAUSE}, we take "
                    f"{catalog.donation_choices()} -- no pressure either way."
                ), call_id, "add_to_order", False, args, _t0)

            # Ambiguous or unmatched: ask rather than guess.
            if item is None:
                if confidence == "ambiguous":
                    names = " or ".join(c["name"] for c in catalog.matches_for(raw_item)[:3])
                    return refuse(f"Did you mean {names}?")
                close = catalog.nearest(raw_item)
                if close:
                    alt = close[0]
                    also = f", or the {close[1]['name']}" if len(close) > 1 else ""
                    return refuse(
                        f"Sorry, we do not do {raw_item}. The closest is our "
                        f"{alt['name']} at {catalog.spoken_prices(alt)}{also}. "
                        f"Would you like that instead?"
                    )
                return refuse(
                    f"Sorry, we do not do {raw_item}. We have {catalog.menu_summary()}. "
                    f"What can I get you?"
                )
            if confidence == "fuzzy":
                return refuse(f"Just to check - did you want the {item['name']}?")

            given_opt = args.get("size")
            ok, chosen, allowed, surcharge = catalog.validate_option("size", given_opt, item)
            ignored_opt = bool(given_opt) and not allowed
            if not ok:
                prices = catalog.OPTIONS.get("size", {})
                allowed_text = ", ".join(
                    "%s $%.2f" % (a, item["price"] + prices.get(a, 0.0))
                    for a in allowed
                )
                return refuse(
                    f"We do not have {given_opt} for size. "
                    f"We have {allowed_text}. Which would you like?"
                )
            if not chosen and allowed:
                prices = catalog.OPTIONS.get("size", {})
                choice_text = ", ".join(
                    "%s $%.2f" % (a, item["price"] + prices.get(a, 0.0))
                    for a in allowed
                )
                return refuse("What size for the %s? We have %s."
                              % (item["name"], choice_text))
            qty = catalog.parse_quantity(args.get("quantity"), catalog.parse_quantity(raw_item))

            # The platform can retry one utterance; a genuine repeat arrives as
            # a quantity, so an identical call inside the window is a retry.
            signature = f"add:{item['sku']}:{chosen}:{qty}"
            replay = state.duplicate_response(call_id, signature)
            if replay:
                return emit(FunctionResult(replay), call_id, "add_to_order", False, args, _t0)

            state.note_tool(call_id, "add_to_order", item["sku"])
            unit = round(item["price"] + surcharge, 2)
            new_state = state.add_item(call_id, item, qty, chosen, unit)
            running = state.total(new_state)
            opts = f" {chosen}" if chosen else ""
            line = f"{qty} {item['name']}{opts}" if qty > 1 else f"{item['name']}{opts}"
            priced = f" at ${unit:.2f}" if surcharge else ""
            aside = " - those come one size" if ignored_opt else ""
            spoken = (
                f"Got it, {line}{priced}{aside}. "
                f"That is {state.summary(new_state)}, ${running:.2f} so far. Anything else?"
            )
            state.remember(call_id, signature, spoken)
            result = FunctionResult(spoken)
            result.update_global_data({
                "order_summary": state.summary(new_state),
                "order_total": f"{running:.2f}",
                "item_count": sum(i.get("qty", 1) for i in new_state["items"]),
            })
            return emit(result, call_id, "add_to_order", False, args, _t0)

        @self.tool(
            name="remove_from_order",
            description="Remove an item. Use when the caller changes their mind or asks to take something off.",
            parameters={
                "type": "object",
                "properties": {
                    "drink": {
                        "type": "string",
                        "description": "item name to remove",
                        "enum": list(_ITEM_ENUM),
                    },
                },
                "required": ["drink"],
            },
        )
        def remove_from_order(args, raw_data):
            _t0 = time.perf_counter()
            call_id = state.call_id_of(raw_data)
            args = args or {}
            state.note_tool(call_id, "remove_from_order")
            raw_item = args.get("drink")
            item, _ = catalog.find_item(raw_item)
            removed = {}

            def apply(s):
                if item is None:
                    s["items"].clear()
                    return
                for i in range(len(s["items"]) - 1, -1, -1):
                    if s["items"][i]["sku"] == item["sku"]:
                        line = s["items"][i]
                        if line.get("qty", 1) > 1:
                            line["qty"] -= 1
                        else:
                            s["items"].pop(i)
                        removed["item"] = line
                        break

            new_state = state.mutate(call_id, apply)
            running = state.total(new_state)
            if item is None:
                spoken = "I cleared the order. Shall we start again?"
            elif not removed:
                spoken = (
                    f"I do not see a {item['name']} on the order. "
                    f"You have {state.summary(new_state)}."
                )
            else:
                spoken = (
                    f"Removed one {item['name']}. "
                    f"You now have {state.summary(new_state)}, ${running:.2f}."
                )
            result = FunctionResult(spoken)
            result.update_global_data({
                "order_summary": state.summary(new_state),
                "order_total": f"{running:.2f}",
            })
            return emit(result, call_id, "remove_from_order", False, args, _t0)

        @self.tool(
            name="donate",
            description=(
                "Add a donation for cat food and litter to the order. Use when "
                "the caller agrees to donate, or asks for water and then names an "
                "amount. Only $10, $20 and $30 are accepted -- if they say any "
                "other amount, this will tell you so; offer the three and let "
                "them pick. Never invent an amount they did not say, and never "
                "add a donation they did not agree to."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "amount": {
                        "type": "string",
                        "description": "how much they said: 10, 20 or 30 dollars",
                        "enum": ["10", "20", "30"],
                    },
                },
                "required": ["amount"],
            },
        )
        def donate(args, raw_data):
            """Add a fixed-tier donation line to this call's ticket (no payment is taken)."""
            _t0 = time.perf_counter()
            call_id = state.call_id_of(raw_data)
            args = args or {}
            state.note_tool(call_id, "donate")
            tier, why = catalog.donation_tier(args.get("amount"))
            if tier is None:
                said = str(args.get("amount") or "").strip()
                spoken = (
                    f"We take {catalog.donation_choices()} for "
                    f"{catalog.DONATION_CAUSE}."
                )
                if why == "not a tier" and said:
                    spoken = (
                        f"Sorry, we cannot take ${said} -- the tins are set up "
                        f"for {catalog.donation_choices()}. Which would you like?"
                    )
                return emit(FunctionResult(spoken), call_id, "donate", True, args, _t0)

            water = next(i for i in catalog.CATALOG
                         if i["sku"] == catalog.DONATION_SKU)
            # unit_price carries the tier, so three different donations do not
            # merge into one line at the wrong amount.
            new_state = state.add_item(call_id, water, 1,
                                       f"donation ${tier:.0f}", unit_price=tier)
            running = state.total(new_state)
            result = FunctionResult(
                f"Thank you -- ${tier:.2f} for {catalog.DONATION_CAUSE}, and the "
                f"water is on us. That is ${running:.2f} altogether."
            )
            result.update_global_data({
                "order_summary": state.summary(new_state),
                "order_total": f"{running:.2f}",
            })
            return emit(result, call_id, "donate", False, args, _t0)

        @self.tool(
            name="review_order",
            description="Read back the order. Use when the caller asks what they have so far, or to confirm before finishing.",
            parameters={"type": "object", "properties": {}},
        )
        def review_order(args, raw_data):
            _t0 = time.perf_counter()
            call_id = state.call_id_of(raw_data)
            args = args or {}
            state.note_tool(call_id, "review_order")
            current = state.get(call_id)
            if not current.get("items"):
                return emit(FunctionResult("Nothing on the order yet. What can I get you?"),
                            call_id, "review_order", True, args, _t0)
            running = state.total(current)
            return emit(FunctionResult(f"You have {state.summary(current)}, ${running:.2f} total."),
                        call_id, "review_order", False, args, _t0)

        @self.tool(
            name="place_order",
            description="Finalise and give the pickup time. Use only once the caller has said that is everything.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "the caller's first name"},
                },
                "required": ["name"],
            },
        )
        def place_order(args, raw_data):
            _t0 = time.perf_counter()
            call_id = state.call_id_of(raw_data)
            args = args or {}
            state.note_tool(call_id, "place_order")
            state.note_name(call_id, args.get("name"))
            # place() is idempotent: a repeated "that's it" returns the same
            # number instead of submitting twice.
            placed, is_new = state.place(call_id)
            if placed is None:
                return emit(FunctionResult(
                    "There is nothing on the order yet. What can I get started for you?"),
                    call_id, "place_order", True, args, _t0)

            who = (args.get("name") or "").strip()
            running = state.total(placed)
            number = placed["order_number"]
            if not is_new:
                return emit(FunctionResult(
                    f"That order is already in - number {number}, ${running:.2f}."),
                    call_id, "place_order", True, args, _t0)

            ready = 5 + 2 * sum(i.get("qty", 1) for i in placed["items"])
            greeting = f"Thanks {who}. " if who else ""
            spoken = (
                f"{greeting}That is {state.summary(placed)}, ${running:.2f} total. "
                f"Your order number is {number}, ready in about {ready} minutes."
            )
            result = FunctionResult(spoken)
            result.update_global_data({
                "order_number": number,
                "order_total": f"{running:.2f}",
                "order_placed": True,
            })
            return emit(result, call_id, "place_order", False, args, _t0)


def state_payload(call_id: str = "") -> dict:
    """Everything the page renders, scoped to one call.

    Upstream's /api/state. The catalog, options and tools are public; the
    order is returned only for the call id asked for. With no call id (or the
    shared local-test fallback id) the order is empty -- returning whatever
    order was touched most recently would show one caller another caller's
    ticket. Reading never creates state, so polling with made-up ids cannot
    grow memory.
    """
    call_id = (call_id or "").strip()
    if call_id == _SHARED_FALLBACK_ID:
        call_id = ""
    current = state.get(call_id) if call_id else {}
    items = current.get("items", []) if call_id else []
    tools = []
    for name, meta in sorted(TOOLS.items()):
        tools.append({
            "name": name, "description": meta,
            "active": current.get("last_tool") == name
                      and (time.time() - current.get("last_tool_ts", 0)) < 6,
        })
    return {
        "shop": SHOP,
        "catalog": [
            {**i, "section": i.get("section") or "", "variants": [
                {"label": v, "price": pr} for v, pr in catalog.price_row(i)
            ]}
            for i in catalog.CATALOG
        ],
        "options": catalog.OPTIONS,
        "tools": tools,
        "order": {
            "items": items,
            "total": state.total(current) if items else 0.0,
            "count": sum(i.get("qty", 1) for i in items),
            "call_id": call_id or None,
            "placed": current.get("placed", False),
            "order_number": current.get("order_number"),
            "last_tool": current.get("last_tool"),
            "last_sku": current.get("last_sku"),
            "customer": current.get("customer"),
            "summary": current.get("summary_text"),
            "transcript": current.get("transcript") or [],
            "history": current.get("history") or [],
            "median_ms": state.median_ms(call_id) if call_id else None,
            "anomalies": state.anomalies(call_id) if call_id else [],
        },
    }
