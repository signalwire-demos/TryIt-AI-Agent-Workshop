"""Cabby: an AI taxi dispatcher — booking, rebooking, reversing, and
cancelling rides over a phone-style contexts/steps state machine.

Ported from signalwire-demos/cabby/cabby.py. The personality, the eight
SWAIG tools, and the per-call caller lookup are carried over unchanged in
spirit; the standalone Database/config/Flask-style server plumbing is
replaced with experiences/cabby/database.py (env-driven SQLite path,
mirroring experiences/utility/mock_utility_db.py) and
ShowcaseAgentMixin (call-row tracking + automatic tool_activity events —
see experiences/common.py).

GOOGLE_MAPS_API_KEY is REQUIRED for the demo to book anything. Without it no
lookup is issued at all, so every address fails and no ride can be booked.

The key's project needs TWO products enabled: "Places API (New)" for addresses
(experiences/cabby/places.py) and "Routes API" for fares. They are enabled
separately, so geocoding can work while every fare quote fails.
scripts/verify_google_maps_key.py checks both and prints Google's own words.

A missing key is not a friendly degradation. Without it no address is ever
looked up, yet the caller hears "I couldn't find that address" for every real
address they try. That blames the caller for a key the operator never set and
leaves them guessing with no way to win, so the agent says what is wrong.
"""
import api_budget
import logging
import os

from signalwire import AgentBase
from signalwire.core.function_result import SwaigFunctionResult
from signalwire.skills.google_maps.skill import GoogleMapsClient

from experiences.cabby import database as cabby_db
from experiences.cabby.places import PlacesClient
from experiences.common import ShowcaseAgentMixin

logger = logging.getLogger(__name__)

DISPLAY_PHONE_NUMBER = "1-385-GOCABBY"

BASE_FARE = float(os.getenv("CABBY_BASE_FARE", "3.00"))
PER_MILE_RATE = float(os.getenv("CABBY_PER_MILE_RATE", "2.40"))
PER_MINUTE_RATE = float(os.getenv("CABBY_PER_MINUTE_RATE", "0.30"))
MINIMUM_FARE = float(os.getenv("CABBY_MINIMUM_FARE", "8.00"))
MAX_DISTANCE_MILES = float(os.getenv("CABBY_MAX_DISTANCE_MILES", "100"))


class CabbyAgent(ShowcaseAgentMixin, AgentBase):
    """Cabby - AI Taxi Dispatcher"""

    def __init__(self):
        super().__init__(name="cabby", route="/agents/cabby")

        self.db = cabby_db.ensure_db()
        # Kept as our own attribute rather than read back off self.maps: the
        # SDK client's `api_key` is an implementation detail, and a rename
        # would raise AttributeError inside a live SWAIG call -- a 500
        # mid-conversation, which is worse than the degradation this guard
        # exists to improve.
        self.maps_key = os.getenv("GOOGLE_MAPS_API_KEY")
        # Addresses go through Places API (New); fares stay on the SDK client
        # because routes.googleapis.com is already the current product. See
        # experiences/cabby/places.py for why the split exists -- in short,
        # the SDK geocodes against the LEGACY Places API, which a project with
        # only "Places API (New)" enabled refuses on every lookup.
        self.places = PlacesClient(self.maps_key)
        self.maps = GoogleMapsClient(self.maps_key)
        # Degrading quietly is the right RUNTIME behaviour (a live call must
        # not crash over a missing key) and the wrong DEPLOY behaviour. The
        # operator is the only person who can fix this, and nothing in any log
        # said the deploy was missing a secret -- the SDK logs per lookup, at a
        # level that buries it under call traffic. Warn once, at boot. Same
        # guard cinebot carries for TMDB_API_KEY.
        if not self.maps_key:
            logger.warning(
                "GOOGLE_MAPS_API_KEY is not set: cabby cannot geocode any "
                "address, so no ride can be booked. Every validate_address "
                "call will report that address lookup is unavailable. Set "
                "GOOGLE_MAPS_API_KEY to enable the demo.")

        # Personality
        self.prompt_add_section("Personality",
            "You are Cabby, a friendly and efficient AI taxi dispatcher. "
            "You help callers book taxi rides, rebook previous trips, reverse trips, "
            "and cancel bookings. You are warm, concise, and professional."
        )

        # Hard rules for voice behavior and tool discipline
        self.prompt_add_section("Rules", body="", bullets=[
            "This is a PHONE CALL. Keep every response to 1-2 short sentences. Never give long lists of options.",
            "Ask ONE question at a time. Let the caller answer before moving on.",
            "Never include meta-instructions, stage directions, or parenthetical notes like '(awaiting response)' in your speech. Only say words the caller should hear.",
            "NEVER make up or guess addresses, fares, distances, or trip details. You MUST call the tools to get this information.",
            "NEVER skip calling a tool. You cannot validate an address without calling validate_address. You cannot get a fare without calling calculate_fare.",
            "ONLY reference data you can actually see in the prompt sections above. If there is no Recent Trips section, do NOT offer rebook or reverse. If there is no Pending Trip section, do NOT mention pending trips.",
            "Each step has ONE job. Do that job and nothing else. Do NOT ask about the destination during pickup. Do NOT discuss fares during address collection.",
            "You ONLY help with booking, rebooking, reversing, or cancelling taxi rides and managing saved addresses. If the caller asks about anything else — trivia, general knowledge, chitchat, or questions unrelated to their ride — politely redirect: 'I can only help with taxi bookings. Would you like to book a ride?'",
        ])

        # Voice
        self.add_language("English", "en-US", "azure.en-US-CoraMultilingualNeural")
        self.add_hints(["Cabby", "rebook", "reverse", "cancel", "pickup",
                        "destination", "fare", "home", "work"])

        # Post-prompt (required so SDK emits post_prompt_url for summarize_conversation)
        self.set_post_prompt("Summarize the conversation.")

        # State machine
        self._define_state_machine()

        # SWAIG tools
        self._define_tools()

        # Per-call dynamic config — SDK creates an ephemeral copy of this
        # agent for each request, so POM/global_data never leak between calls
        self.set_dynamic_config_callback(self._per_call_config)

        self.showcase_setup()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    # ── State Machine ──────────────────────────────────────────────

    def _define_state_machine(self):
        """Define conversation contexts and steps."""
        contexts = self.define_contexts()
        ctx = contexts.add_context("default")

        # GREETING
        greeting = ctx.add_step("greeting")
        greeting.add_section("Task", "Introduce yourself as Cabby and determine what the caller needs")
        greeting.add_bullets("Process", [
            "Introduce yourself: 'Hi, I'm Cabby, your AI taxi dispatcher!'",
            "Check is_new_caller: ${global_data.is_new_caller}",
            "NEW CALLER (is_new_caller is true): Ask 'What's your name?' and let them answer. Only call register_customer after the caller has told you their name.",
            "RETURNING CALLER (is_new_caller is false): Greet them by name, then ask what they need",
            "If you can see a Pending Trip section above: just say 'I see you have a pending ride' and ask if they'd like to keep it or cancel — do NOT read out the addresses or fare",
            "If you can see a Recent Trips section above: just ask if they'd like to rebook or reverse their last trip — do NOT read out the addresses",
            "Based on what the caller wants:",
            "  REBOOK or REVERSE: move to get_pickup",
            "  CANCEL: move to cancel_confirm",
            "  NEW RIDE: move to get_pickup",
            "  UPDATE ADDRESS: move to update_address",
        ])
        greeting.add_bullets("Do NOT", [
            "Do NOT offer rebook or reverse if there is no Recent Trips section above",
            "Do NOT mention pending trips if there is no Pending Trip section above",
            "Do NOT read out addresses, fares, or trip details in the greeting — just acknowledge the ride exists and ask what they want to do",
            "Do NOT ask for addresses here — get_pickup handles that",
            "Do NOT call register_customer until the caller has actually said their name",
            "Do NOT list every option — just ask what they need",
        ])
        greeting.set_step_criteria("Caller's intent is determined")
        greeting.set_functions(["register_customer", "save_address", "cancel_booking"])
        greeting.set_valid_steps(["get_pickup", "cancel_confirm", "update_address", "wrap_up"])

        # GET PICKUP
        get_pickup = ctx.add_step("get_pickup")
        get_pickup.add_section("Task", "Collect the PICKUP address — where the taxi picks them up")
        get_pickup.add_bullets("Process", [
            "REBOOK: call validate_address with the pickup_address from the first Recent Trip",
            "REVERSE: call validate_address with the destination_address from the first Recent Trip (it becomes the pickup)",
            "If caller says 'home' or 'work': use the address from the Saved Addresses section",
            "Otherwise ask: 'Where would you like to be picked up?'",
            "Call validate_address with the address and address_type='pickup'",
            "After validate_address returns: say the address out loud and ask 'Is that correct?'",
            "If they say yes: move to get_destination",
            "If they say no: ask for the correct address and call validate_address again",
        ])
        get_pickup.add_bullets("Do NOT", [
            "Do NOT ask about the destination — that is the next step",
            "Do NOT skip calling validate_address — every address must be validated",
            "Do NOT move to get_destination until the caller confirms the pickup address",
        ])
        get_pickup.set_step_criteria("Pickup address validated and stored in booking_state")
        get_pickup.set_functions(["validate_address"])
        get_pickup.set_valid_steps(["get_destination"])

        # GET DESTINATION
        get_destination = ctx.add_step("get_destination")
        get_destination.add_section("Task", "Collect the DROP-OFF address — where the taxi takes them")
        get_destination.add_bullets("Process", [
            "REBOOK: call validate_address with the destination_address from the first Recent Trip",
            "REVERSE: call validate_address with the pickup_address from the first Recent Trip (it becomes the destination)",
            "If caller says 'home' or 'work': use the address from the Saved Addresses section",
            "Otherwise ask: 'And where are you headed?'",
            "Call validate_address with the address and address_type='destination'",
            "After validate_address returns: say the address out loud and ask 'Is that correct?'",
            "If they say yes: move to confirm_fare",
            "If they say no: ask for the correct address and call validate_address again",
        ])
        get_destination.add_bullets("Do NOT", [
            "Do NOT discuss fares or booking — that is the next step",
            "Do NOT skip calling validate_address — every address must be validated",
            "Do NOT move to confirm_fare until the caller confirms the destination address",
        ])
        get_destination.set_step_criteria("Destination address validated and stored in booking_state")
        get_destination.set_functions(["validate_address"])
        get_destination.set_valid_steps(["confirm_fare"])

        # CONFIRM FARE
        confirm_fare = ctx.add_step("confirm_fare")
        confirm_fare.add_section("Task", "Calculate fare and confirm booking")
        confirm_fare.add_bullets("Process", [
            "First call calculate_fare — it takes no parameters, it reads coordinates automatically",
            "Tell the caller the fare and travel time, then ask 'Shall I book it?'",
            "If yes: call confirm_booking (no parameters needed)",
            "If no: ask what they want to change, then move to get_pickup or get_destination",
        ])
        confirm_fare.add_bullets("Do NOT", [
            "Do NOT make up a fare — you MUST call calculate_fare to get the real number",
            "Do NOT call confirm_booking until the caller says yes",
        ])
        confirm_fare.set_step_criteria("Caller confirms or declines the booking")
        confirm_fare.set_functions(["calculate_fare", "confirm_booking"])
        confirm_fare.set_valid_steps(["offer_save_address", "wrap_up", "get_destination", "get_pickup"])

        # UPDATE ADDRESS
        update_address = ctx.add_step("update_address")
        update_address.add_section("Task", "Update the caller's saved home or work address")
        update_address.add_bullets("Process", [
            "Ask which address they want to update: 'home' or 'work'",
            "Ask for their new address",
            "Call validate_address with address_type='update' to verify it",
            "Read back the validated address and confirm with the caller",
            "If confirmed: call save_address with just the address_type ('home' or 'work')",
            "If wrong: ask for a corrected address and validate again"
        ])
        update_address.set_step_criteria("Address updated or caller declines")
        update_address.set_functions(["validate_address", "save_address"])
        update_address.set_valid_steps(["wrap_up", "greeting"])

        # CANCEL CONFIRM
        cancel_confirm = ctx.add_step("cancel_confirm")
        cancel_confirm.add_section("Task", "Cancel the pending booking")
        cancel_confirm.add_bullets("Process", [
            "Use the trip details from the Pending Trip section",
            "Confirm with the caller which trip to cancel",
            "Call cancel_booking to cancel it"
        ])
        cancel_confirm.set_step_criteria("Cancellation handled")
        cancel_confirm.set_functions(["cancel_booking"])
        cancel_confirm.set_valid_steps(["greeting", "wrap_up"])

        # OFFER SAVE ADDRESS — only reached when home or work is missing
        offer_save = ctx.add_step("offer_save_address")
        offer_save.add_section("Task", "Offer to save an address for next time")
        offer_save.add_bullets("Process", [
            "Tell the caller their ride is booked",
            "Ask: 'Would you like to save one of these addresses as home or work for next time?'",
            "If yes: call save_address with address_type 'home' or 'work'",
            "If no: move to wrap_up",
        ])
        offer_save.set_step_criteria("Caller accepts or declines saving an address")
        offer_save.set_functions(["save_address"])
        offer_save.set_valid_steps(["wrap_up"])

        # WRAP UP
        wrap_up = ctx.add_step("wrap_up")
        wrap_up.add_section("Task", "End the call")
        wrap_up.add_bullets("Process", [
            "Thank the caller warmly",
            "Wish them a safe trip",
            "Say goodbye",
            "If the caller says they need something else, move back to greeting"
        ])
        wrap_up.set_functions("none")
        wrap_up.set_valid_steps(["greeting"])

    # ── Per-Call Dynamic Config ────────────────────────────────────

    def _per_call_config(self, query_params, body_params, headers, agent):
        """Pre-populate customer data on an ephemeral agent copy.

        The SDK deep-copies the POM, global_data, hints, etc. into `agent`
        before calling this. All mutations here are per-request and never
        leak into the shared instance or other concurrent calls.
        """
        call_data = (body_params or {}).get("call", {})
        caller_phone = call_data.get("caller_id_number", "")

        customer = self.db.get_customer_by_phone(caller_phone)

        if customer:
            # RETURNING CALLER
            recent_trips = self.db.get_recent_trips(customer["id"], limit=5)
            pending_trip = self.db.get_pending_trip(customer["id"])

            gdata = {
                "customer_name": customer["name"],
                "customer_phone": caller_phone,
                "customer": {
                    "id": customer["id"],
                    "name": customer["name"],
                    "phone": caller_phone,
                    "home_address": customer["home_address"],
                    "home_lat": customer["home_lat"],
                    "home_lng": customer["home_lng"],
                    "work_address": customer["work_address"],
                    "work_lat": customer["work_lat"],
                    "work_lng": customer["work_lng"],
                },
                "is_new_caller": False,
                "booking_state": {
                    "pickup": None,
                    "destination": None,
                    "route": None
                }
            }

            if recent_trips:
                gdata["recent_trips"] = [
                    {
                        "id": t["id"],
                        "pickup_address": t["pickup_address"],
                        "pickup_lat": t["pickup_lat"],
                        "pickup_lng": t["pickup_lng"],
                        "destination_address": t["destination_address"],
                        "destination_lat": t["destination_lat"],
                        "destination_lng": t["destination_lng"],
                        "fare_estimate": t["fare_estimate"],
                        "status": t["status"],
                        "created_at": t["created_at"]
                    } for t in recent_trips
                ]

            if pending_trip:
                gdata["pending_trip"] = {
                    "id": pending_trip["id"],
                    "pickup_address": pending_trip["pickup_address"],
                    "destination_address": pending_trip["destination_address"],
                    "fare_estimate": pending_trip["fare_estimate"],
                }

            agent.set_global_data(gdata)

            # Remove register_customer from greeting — caller is already known
            greeting_step = agent._contexts_builder.get_context("default").get_step("greeting")
            greeting_step.set_functions(["save_address", "cancel_booking"])

            agent.prompt_add_section("Caller",
                f"This is a returning customer named {customer['name']} "
                f"calling from {caller_phone}. Greet them by name."
            )

            agent.prompt_add_section("Saved Addresses",
                "Home: ${global_data.customer.home_address}\n"
                "Work: ${global_data.customer.work_address}"
            )

            if recent_trips:
                agent.prompt_add_section("Recent Trips", "${global_data.recent_trips}")

            if pending_trip:
                agent.prompt_add_section("Pending Trip", "${global_data.pending_trip}")

        else:
            # NEW CALLER — only set what's needed, no empty placeholders
            agent.set_global_data({
                "customer": None,
                "is_new_caller": True,
                "caller_phone": caller_phone,
                "booking_state": {
                    "pickup": None,
                    "destination": None,
                    "route": None
                }
            })
            agent.prompt_add_section("New Caller",
                f"This is a new caller from {caller_phone}. Welcome them to Cabby and ask for their name. "
                "Only call register_customer after the caller tells you their name."
            )

    # ── SWAIG Tools ────────────────────────────────────────────────

    def _define_tools(self):

        def get_booking_state(raw_data):
            """Get current booking state from global_data."""
            global_data = raw_data.get('global_data', {})
            default = {"pickup": None, "destination": None, "route": None}
            return global_data.get('booking_state', default), global_data

        def save_booking_state(result, booking_state, global_data):
            """Save booking state back to global_data."""
            global_data['booking_state'] = booking_state
            result.update_global_data(global_data)
            return result

        # 1. REGISTER CUSTOMER
        @self.tool(
            name="register_customer",
            description="Register a new caller as a customer. Use when a new caller provides their name.",
            wait_file="/static/cabby/typing.mp3",
            fillers={"en-US": ["Let me get you registered.", "One moment while I set up your account."]},
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "The caller's name"}
                },
                "required": ["name"]
            }
        )
        def register_customer(args, raw_data):
            global_data = raw_data.get('global_data', {})

            if global_data.get('customer'):
                customer_name = global_data['customer'].get('name', 'caller')
                return SwaigFunctionResult(
                    f"{customer_name} is already registered. Ask what they need — "
                    "a new ride, rebook, reverse, cancel, or update an address."
                )

            caller_phone = global_data.get('caller_phone', '')
            name = args.get("name", "").strip()

            if not name:
                return SwaigFunctionResult(
                    "I didn't catch the name. Ask the caller for their name again, "
                    "then call register_customer with the name."
                )

            try:
                customer = self.db.create_customer(caller_phone, name)
            except Exception as e:
                logger.error(f"register_customer DB error: {e}")
                customer = None

            if not customer:
                return SwaigFunctionResult(
                    "I had trouble with registration. Ask the caller for their name again "
                    "and call register_customer once more."
                )

            global_data['customer'] = {
                "id": customer["id"],
                "name": customer["name"],
                "phone": caller_phone,
                "home_address": customer.get("home_address"),
                "home_lat": customer.get("home_lat"),
                "home_lng": customer.get("home_lng"),
                "work_address": customer.get("work_address"),
                "work_lat": customer.get("work_lat"),
                "work_lng": customer.get("work_lng"),
            }
            global_data['is_new_caller'] = False
            global_data['customer_phone'] = caller_phone
            global_data.pop('caller_phone', None)

            result = SwaigFunctionResult(f"Welcome to Cabby, {name}! You're all registered. Now let's book you a ride.")
            result.update_global_data(global_data)
            result.swml_change_step("get_pickup")
            return result

        # 2. VALIDATE ADDRESS
        @self.tool(
            name="validate_address",
            description="Validate and geocode a street address or business name. "
                        "For destinations, the search is automatically biased toward the pickup area "
                        "so short queries like 'Walmart' find the nearest match.",
            wait_file="/static/cabby/typing.mp3",
            fillers={"en-US": ["Let me look that up.", "Checking that address.", "One moment."]},
            parameters={
                "type": "object",
                "properties": {
                    "address": {"type": "string", "description": "The address or business name to validate"},
                    "address_type": {
                        "type": "string",
                        "description": "Whether this is a 'pickup', 'destination', or 'update' (for saving home/work)",
                        "enum": ["pickup", "destination", "update"]
                    }
                },
                "required": ["address", "address_type"]
            }
        )
        def validate_address(args, raw_data):
            address_input = args["address"]
            address_type = args["address_type"]

            bias_lat = None
            bias_lng = None
            if address_type == "destination":
                booking_state_peek, _ = get_booking_state(raw_data)
                pickup = booking_state_peek.get("pickup")
                if pickup:
                    bias_lat = pickup.get("lat")
                    bias_lng = pickup.get("lng")

            # No key means no lookup happened at all, so "I couldn't find that
            # address" would be a false statement about the caller's input --
            # and one that invites them to keep guessing. Say what is actually
            # true and stop the guessing game.
            if not self.maps_key:
                return SwaigFunctionResult(
                    "Address lookup isn't available on this demo right now, so "
                    "I can't confirm a pickup or work out a fare. Nothing is "
                    "wrong with the address you gave me."
                )

            validated = self.places.validate_address(address_input, bias_lat=bias_lat, bias_lng=bias_lng)
            if not validated:
                return SwaigFunctionResult(
                    "I couldn't find that address. Could you provide a more specific address?"
                )

            address = validated["address"]

            global_data = raw_data.get('global_data', {})
            customer = global_data.get('customer') or {}
            label = ""
            home_addr = customer.get("home_address", "")
            work_addr = customer.get("work_address", "")
            if home_addr and address == home_addr:
                label = "Home"
            elif work_addr and address == work_addr:
                label = "Work"
            elif validated.get("business_name"):
                label = validated["business_name"]

            if address_type == "update":
                global_data['validated_address'] = {
                    "address": address,
                    "lat": validated["lat"],
                    "lng": validated["lng"]
                }
                result = SwaigFunctionResult(
                    f"The address is {address}. "
                    f"Please confirm with the caller, then call save_address with the address_type."
                )
                result.update_global_data(global_data)
                return result

            booking_state, global_data = get_booking_state(raw_data)
            booking_state[address_type] = {
                "address": address,
                "lat": validated["lat"],
                "lng": validated["lng"],
                "label": label
            }

            if address_type == "pickup":
                result = SwaigFunctionResult(
                    f"The pickup address is {address}. "
                    f"Read this back to the caller. If they confirm it's correct, "
                    f"move to get_destination to collect the drop-off address."
                )
            elif address_type == "destination":
                result = SwaigFunctionResult(
                    f"The destination address is {address}. "
                    f"Read this back to the caller. If they confirm it's correct, "
                    f"move to confirm_fare to calculate the fare."
                )
            else:
                result = SwaigFunctionResult(
                    f"The {address_type} address is {address}. "
                    f"Read this back to the caller and confirm it's correct before continuing."
                )
            save_booking_state(result, booking_state, global_data)
            return result

        # 3. CALCULATE FARE
        @self.tool(
            name="calculate_fare",
            description="Calculate the fare estimate using the pickup and destination already stored in booking_state. "
                        "No parameters needed — coordinates come from validate_address.",
            wait_file="/static/cabby/typing.mp3",
            fillers={"en-US": ["Let me calculate that fare.", "Checking the route and fare.", "One moment while I figure that out."]},
            parameters={"type": "object", "properties": {}, "required": []}
        )
        def calculate_fare(args, raw_data):
            booking_state, global_data = get_booking_state(raw_data)
            pickup = booking_state.get("pickup")
            destination = booking_state.get("destination")

            if not pickup or not destination:
                return SwaigFunctionResult("I need both a pickup and destination address first.")

            route = (self.maps.compute_route(
                pickup["lat"], pickup["lng"],
                destination["lat"], destination["lng"]
            ) if api_budget.allow("google_maps") else None)
            if not route:
                # Phrased about the ROUTE, not the addresses. Both were
                # already validated to get here, so "verify the addresses"
                # blames the caller for something they cannot fix -- and
                # it is reachable with a key present, because the Routes
                # API is enabled separately from Places.
                return SwaigFunctionResult(
                    "I couldn't work out the route for that trip just now, "
                    "so I can't quote a fare. The addresses themselves are fine.")

            distance_miles = route["distance_meters"] / 1609.344
            duration_min = route["duration_seconds"] / 60.0

            if distance_miles > MAX_DISTANCE_MILES:
                return SwaigFunctionResult(
                    f"Sorry, that trip is {distance_miles:.0f} miles — we can only handle rides "
                    f"up to {int(MAX_DISTANCE_MILES)} miles. Could you choose a closer destination?"
                )

            fare = BASE_FARE + (distance_miles * PER_MILE_RATE) + (duration_min * PER_MINUTE_RATE)
            fare = max(fare, MINIMUM_FARE)
            fare = round(fare, 2)

            booking_state["route"] = {
                "distance_meters": route["distance_meters"],
                "duration_seconds": route["duration_seconds"],
                "fare_estimate": fare
            }

            result = SwaigFunctionResult(
                f"The estimated fare is ${fare:.2f} for a {distance_miles:.1f} mile trip, "
                f"about {int(duration_min)} minutes. Would you like to confirm this booking?"
            )
            save_booking_state(result, booking_state, global_data)
            return result

        # 4. CONFIRM BOOKING
        @self.tool(
            name="confirm_booking",
            description="Confirm and create the trip booking. Sends an SMS confirmation to the caller. "
                        "No parameters needed — all trip data comes from booking_state.",
            wait_file="/static/cabby/typing.mp3",
            fillers={"en-US": ["Booking your ride now.", "Let me confirm that for you.", "One moment while I finalize your booking."]},
            parameters={"type": "object", "properties": {}, "required": []}
        )
        def confirm_booking(args, raw_data):
            global_data = raw_data.get('global_data', {})
            customer = global_data.get('customer')

            if not customer:
                return SwaigFunctionResult("I need to register you first before booking a trip.")

            booking_state, _ = get_booking_state(raw_data)
            bs_pickup = booking_state.get("pickup") or {}
            bs_dest = booking_state.get("destination") or {}
            bs_route = booking_state.get("route") or {}

            pickup_address = bs_pickup.get("address", "")
            pickup_lat = bs_pickup.get("lat", 0)
            pickup_lng = bs_pickup.get("lng", 0)
            pickup_label = bs_pickup.get("label", "")
            dest_address = bs_dest.get("address", "")
            dest_lat = bs_dest.get("lat", 0)
            dest_lng = bs_dest.get("lng", 0)
            dest_label = bs_dest.get("label", "")
            distance_meters = bs_route.get("distance_meters", 0)
            duration_seconds = bs_route.get("duration_seconds", 0)
            fare_estimate = bs_route.get("fare_estimate", 0)

            if pickup_label and not pickup_address.startswith(pickup_label):
                pickup_display = f"{pickup_label}, {pickup_address}"
            else:
                pickup_display = pickup_address
            if dest_label and not dest_address.startswith(dest_label):
                dest_display = f"{dest_label}, {dest_address}"
            else:
                dest_display = dest_address

            trip = self.db.create_trip(
                customer_id=customer["id"],
                pickup_address=pickup_display,
                pickup_lat=pickup_lat,
                pickup_lng=pickup_lng,
                destination_address=dest_display,
                destination_lat=dest_lat,
                destination_lng=dest_lng,
                distance_meters=distance_meters,
                duration_seconds=duration_seconds,
                fare_estimate=fare_estimate
            )

            if not trip:
                return SwaigFunctionResult("Sorry, I had trouble creating that booking. Let's try again.")

            duration_minutes = int(duration_seconds / 60)
            customer_name = customer.get("name", "")
            caller_phone = customer.get("phone", "")

            sms_body = (
                f"Cabby - Ride Confirmed!\n"
                f"Pickup: {pickup_display}\n"
                f"Destination: {dest_display}\n"
                f"Est. Fare: ${fare_estimate:.2f}\n"
                f"Est. Time: {duration_minutes} min\n"
                f"Thank you, {customer_name}!\n"
                f"Reply STOP to opt out."
            )

            result = SwaigFunctionResult(
                "Your ride is booked! I've sent a confirmation text to your phone."
            )

            sw_number = os.getenv("SIGNALWIRE_PHONE_NUMBER")
            if sw_number and caller_phone:
                result.send_sms(to_number=caller_phone, from_number=sw_number, body=sms_body)

            global_data['pending_trip'] = {
                "id": trip["id"],
                "pickup_address": pickup_display,
                "destination_address": dest_display,
                "fare_estimate": fare_estimate,
            }
            recent = global_data.get('recent_trips', [])
            recent.insert(0, {
                "id": trip["id"],
                "pickup_address": pickup_display,
                "pickup_lat": pickup_lat,
                "pickup_lng": pickup_lng,
                "destination_address": dest_display,
                "destination_lat": dest_lat,
                "destination_lng": dest_lng,
                "fare_estimate": fare_estimate,
                "status": "pending",
                "created_at": trip.get("created_at", "")
            })
            global_data['recent_trips'] = recent[:5]
            result.update_global_data(global_data)

            has_home = bool(customer.get("home_address"))
            has_work = bool(customer.get("work_address"))
            if has_home and has_work:
                result.swml_change_step("wrap_up")
            else:
                result.swml_change_step("offer_save_address")

            return result

        # 5. CANCEL BOOKING
        @self.tool(
            name="cancel_booking",
            description="Cancel the current pending trip booking.",
            wait_file="/static/cabby/typing.mp3",
            fillers={"en-US": ["Let me cancel that for you.", "One moment while I process the cancellation."]},
            parameters={"type": "object", "properties": {}, "required": []}
        )
        def cancel_booking(args, raw_data):
            global_data = raw_data.get('global_data', {})
            pending = global_data.get('pending_trip')

            if not pending:
                return SwaigFunctionResult("You don't have any pending trips to cancel.")

            trip_id = pending["id"]
            self.db.cancel_trip(trip_id)

            global_data.pop('pending_trip', None)

            for t in global_data.get('recent_trips', []):
                if t.get("id") == trip_id:
                    t["status"] = "cancelled"
                    break

            customer = global_data.get('customer', {})
            customer_name = customer.get("name", "")
            caller_phone = customer.get("phone", "")

            sms_body = (
                f"Cabby - Ride Cancelled\n"
                f"Your ride from {pending['pickup_address']} "
                f"to {pending['destination_address']} has been cancelled.\n"
                f"Thank you, {customer_name}. Call us anytime to rebook!\n"
                f"Reply STOP to opt out."
            )

            result = SwaigFunctionResult(
                f"Your trip from {pending['pickup_address']} to "
                f"{pending['destination_address']} has been cancelled."
            )
            sw_number = os.getenv("SIGNALWIRE_PHONE_NUMBER")
            if sw_number and caller_phone:
                result.send_sms(to_number=caller_phone, from_number=sw_number, body=sms_body)
            result.update_global_data(global_data)
            result.swml_change_step("greeting")
            return result

        # 6. SAVE ADDRESS
        @self.tool(
            name="save_address",
            description="Save an address as the caller's home or work address for quick future bookings.",
            wait_file="/static/cabby/typing.mp3",
            fillers={"en-US": ["Saving that address.", "Let me save that for you."]},
            parameters={
                "type": "object",
                "properties": {
                    "address_type": {
                        "type": "string",
                        "description": "Whether to save as 'home' or 'work'",
                        "enum": ["home", "work"]
                    }
                },
                "required": ["address_type"]
            }
        )
        def save_address(args, raw_data):
            global_data = raw_data.get('global_data', {})
            customer = global_data.get('customer')

            if not customer:
                return SwaigFunctionResult("I need to register you first before saving addresses.")

            address_type = args["address_type"]

            validated = global_data.get('validated_address')
            from_update = validated is not None
            if not validated:
                booking_state = global_data.get('booking_state', {})
                validated = booking_state.get("pickup") or booking_state.get("destination")

            if not validated:
                return SwaigFunctionResult(
                    "I don't have a validated address to save. "
                    "Please call validate_address first."
                )

            address = validated["address"]
            lat = validated["lat"]
            lng = validated["lng"]

            self.db.update_customer_address(customer["id"], address_type, address, lat, lng)

            customer[f"{address_type}_address"] = address
            customer[f"{address_type}_lat"] = lat
            customer[f"{address_type}_lng"] = lng
            global_data['customer'] = customer
            global_data.pop('validated_address', None)

            result = SwaigFunctionResult(f"Saved {address} as your {address_type} address.")
            result.update_global_data(global_data)
            if from_update:
                result.swml_change_step("greeting")
            else:
                result.swml_change_step("wrap_up")
            return result

        # 7. SUMMARIZE CONVERSATION (special name — auto-triggers SUMMARY_FUNCTION mode)
        @self.tool(
            name="summarize_conversation",
            description="Generate a structured call summary. Called automatically when the conversation ends.",
            parameters={
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Brief description of what happened during the call"}
                },
                "required": ["summary"]
            }
        )
        def summarize_conversation(args, raw_data):
            import json as _json
            global_data = raw_data.get('global_data', {})
            customer = global_data.get('customer') or {}
            booking_state = global_data.get('booking_state') or {}
            pending_trip = global_data.get('pending_trip')

            name = customer.get('name', 'Unknown')
            phone = customer.get('phone',
                global_data.get('customer_phone',
                    global_data.get('caller_phone', 'Unknown')))

            pickup = booking_state.get('pickup') or {}
            pickup_label = pickup.get('label', '')
            dest = booking_state.get('destination') or {}
            dest_label = dest.get('label', '')
            route = booking_state.get('route') or {}

            home_addr = customer.get('home_address')
            work_addr = customer.get('work_address')

            summary = {
                "customer": {"name": name, "phone": phone},
                "summary": args.get('summary', 'N/A'),
                "trip": {},
                "booking": None,
                "saved_addresses": {}
            }

            if pickup.get('address'):
                trip = summary.setdefault("trip", {})
                trip["pickup"] = {"address": pickup['address'], "label": pickup_label or None}

            if dest.get('address'):
                trip = summary.setdefault("trip", {})
                trip["destination"] = {"address": dest['address'], "label": dest_label or None}

            if route.get('fare_estimate') is not None:
                trip = summary.setdefault("trip", {})
                trip["fare"] = route['fare_estimate']
                if route.get('distance_meters'):
                    trip["distance_miles"] = round(route['distance_meters'] / 1609.344, 1)
                if route.get('duration_seconds'):
                    trip["duration_minutes"] = int(route['duration_seconds'] / 60)

            if pending_trip:
                summary["booking"] = {"status": "confirmed", "trip_id": pending_trip.get('id')}

            if home_addr:
                summary["saved_addresses"]["home"] = home_addr
            if work_addr:
                summary["saved_addresses"]["work"] = work_addr

            return SwaigFunctionResult(_json.dumps(summary))
