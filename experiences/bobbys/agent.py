"""Bobby's Table - Restaurant Reservation Agent (Showcase port)."""

import logging
import random
from datetime import datetime

from signalwire import AgentBase
from signalwire.core.function_result import SwaigFunctionResult

from experiences.common import ShowcaseAgentMixin

logger = logging.getLogger(__name__)

TIME_SLOTS = ["17:00", "18:00", "19:00", "20:00", "21:00"]  # 5pm-9pm
MAX_PER_SLOT = 5  # Maximum reservations per time slot
MAX_PARTY_SIZE = 20


# ═════════════════════════════════════════════════════════════════════════════
# Agent Definition
# ═════════════════════════════════════════════════════════════════════════════

class BobbysAgent(ShowcaseAgentMixin, AgentBase):
    """Bobby's Table - Restaurant Reservation Agent.

    Uses a multi-context workflow to guide callers through making,
    modifying, or cancelling reservations. Reservation and availability
    state live on the instance (self.reservations / self.availability)
    as an in-memory store shared across all calls to this agent instance
    (it powers the host dashboard API) and cleared on restart.
    """

    def __init__(self):
        super().__init__(
            name="bobbys",
            route="/agents/bobbys",
        )

        # Instance-scoped reservation store (was module-level in the source demo).
        self.reservations = {}
        self.availability = {}

        self._setup_prompts()
        self._setup_contexts()
        self._setup_functions()

        self.add_language("English", "en-US", "elevenlabs.adam")
        self.add_hints([
            "Bobby's Table",
            "reservation",
            "party of",
            "five PM", "six PM", "seven PM", "eight PM", "nine PM",
            "17:00", "18:00", "19:00", "20:00", "21:00"
        ])

        # Post-prompt summary; the URL is injected by app wiring (app.py),
        # not read from the environment here.
        self.set_post_prompt(
            "Summarize the reservation call including: "
            "whether a reservation was made, modified, or cancelled; "
            "the guest name, party size, date and time if applicable; "
            "and any special requests mentioned."
        )

        self.showcase_setup()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        self.set_param("end_of_speech_timeout", 700)
        self.set_param("video_idle_file", "https://mcdn.signalwire.com/videos/2026_sigmond_idle_1080.mp4")
        self.set_param("video_talking_file", "https://mcdn.signalwire.com/videos/2026_sigmond_talking_1080.mp4")
        return super().on_swml_request(request_data, callback_path, request)

    # ─────────────────────────────────────────────────────────────────────
    # Reservation store helpers (instance-scoped)
    # ─────────────────────────────────────────────────────────────────────
    @staticmethod
    def generate_confirmation_number():
        """Generate a unique 6-digit confirmation number."""
        return str(random.randint(100000, 999999))

    @staticmethod
    def say_digits(number_str: str) -> str:
        """Convert a number string to spoken words for TTS.

        Example: "123456" -> "one two three four five six"
        """
        digit_words = {
            '0': 'zero', '1': 'one', '2': 'two', '3': 'three', '4': 'four',
            '5': 'five', '6': 'six', '7': 'seven', '8': 'eight', '9': 'nine'
        }
        return ' '.join(digit_words.get(d, d) for d in number_str)

    def get_slot_availability(self, date: str, time_slot: str) -> dict:
        """Check availability for a specific date and time slot."""
        if date not in self.availability:
            self.availability[date] = {
                slot: {"max": MAX_PER_SLOT, "booked": 0, "reservation_ids": []}
                for slot in TIME_SLOTS
            }

        slot = self.availability[date].get(time_slot)
        if not slot:
            return {"available": False, "remaining": 0, "reason": "Invalid time slot"}

        remaining = slot["max"] - slot["booked"]
        return {
            "available": remaining > 0,
            "remaining": remaining,
            "reason": None if remaining > 0 else "Time slot is fully booked"
        }

    def book_slot(self, date: str, time_slot: str, reservation_id: str) -> bool:
        """Book a time slot for a reservation."""
        avail = self.get_slot_availability(date, time_slot)
        if not avail["available"]:
            return False

        self.availability[date][time_slot]["booked"] += 1
        self.availability[date][time_slot]["reservation_ids"].append(reservation_id)
        return True

    def release_slot(self, date: str, time_slot: str, reservation_id: str):
        """Release a booked time slot."""
        if date in self.availability and time_slot in self.availability[date]:
            slot = self.availability[date][time_slot]
            if reservation_id in slot["reservation_ids"]:
                slot["reservation_ids"].remove(reservation_id)
                slot["booked"] = max(0, slot["booked"] - 1)

    # ─────────────────────────────────────────────────────────────────────
    # Prompts
    # ─────────────────────────────────────────────────────────────────────
    def _setup_prompts(self):
        """Configure the agent's personality."""
        self.prompt_add_section(
            "Role",
            "You are the host at Bobby's Table, an upscale restaurant. "
            "You help guests make, modify, or cancel reservations. "
            "Be warm, professional, and welcoming."
        )

        self.prompt_add_section(
            "Reservation Flow",
            "When collecting a new reservation, gather info in this order: "
            "1) Name, 2) Party size, 3) Date (convert 'tomorrow' etc to YYYY-MM-DD), "
            "4) Time slot, 5) Phone number, 6) Special requests. "
            "Call each function as you collect each piece of info. "
            "After special requests, the system will show confirmation."
        )

        self.prompt_add_section(
            "Guidelines",
            bullets=[
                "Always confirm reservation details before finalizing",
                "Suggest alternative times if requested slot is full",
                "Convert natural language dates to YYYY-MM-DD format"
            ]
        )

        self.prompt_add_section(
            "Time Slots",
            f"Available time slots are: {', '.join(TIME_SLOTS)} (5 PM to 9 PM). "
            f"Maximum party size is {MAX_PARTY_SIZE}."
        )

    # ─────────────────────────────────────────────────────────────────────
    # Contexts
    # ─────────────────────────────────────────────────────────────────────
    def _setup_contexts(self):
        """Define multi-context workflow for reservation process."""
        contexts = self.define_contexts()

        # Greeting Context - Entry point
        greeting = contexts.add_context("greeting")
        greeting.add_step("welcome") \
            .set_text(
                "Welcome to Bobby's Table! I can help you make a new reservation "
                "or look up an existing one. What would you like to do?"
            ) \
            .set_step_criteria("Customer indicates their intent") \
            .set_valid_steps(["next"])
        greeting.add_step("ready") \
            .set_text("How can I help you today?") \
            .set_functions(["start_new_reservation", "lookup_reservation"])

        # New Reservation Context - Collect all reservation details.
        # Single step with ALL collection functions - AI decides which to call.
        new_res = contexts.add_context("new_reservation")
        new_res.add_step("collect") \
            .set_text("Let's get your reservation details.") \
            .set_step_criteria("All reservation details have been collected") \
            .set_functions([
                "set_reservation_name",
                "set_party_size",
                "set_reservation_date",
                "set_reservation_time",
                "set_phone_number",
                "set_special_requests",
                "check_availability",
                "cancel_flow"
            ])

        # Confirmation Context - Review and confirm
        confirm = contexts.add_context("confirmation")
        confirm.add_step("confirm") \
            .set_text("Please review your reservation details.") \
            .set_functions(["confirm_reservation", "cancel_flow"])

        # Manage Context - Lookup, modify, or cancel existing reservations
        manage = contexts.add_context("manage")
        manage.add_step("found") \
            .set_text("I found your reservation. Would you like to modify or cancel it?") \
            .set_functions(["modify_reservation", "cancel_existing_reservation", "cancel_flow"])

    # ─────────────────────────────────────────────────────────────────────
    # Tools
    # ─────────────────────────────────────────────────────────────────────
    def _setup_functions(self):
        """Define SWAIG functions for reservation workflow."""

        # ── Start New Reservation ───────────────────────────────────────
        @self.tool(
            name="start_new_reservation",
            description="Start making a new reservation. Use when customer wants to book a table. After this, collect: name, party size, date, time, phone, then special requests."
        )
        def start_new_reservation(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            return (
                SwaigFunctionResult("Wonderful! Let's get you a table. May I have the name for the reservation?")
                .swml_change_context("new_reservation")
                .update_global_data({"pending_reservation": {}})
            )

        # ── Set Reservation Name ─────────────────────────────────────────
        @self.tool(
            name="set_reservation_name",
            description="Record the guest's name for the reservation. After setting name, ask for party size.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The name for the reservation"
                    }
                },
                "required": ["name"]
            }
        )
        def set_reservation_name(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            name = args.get("name", "")
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            pending = global_data.get("pending_reservation", {})

            pending["name"] = name
            global_data["pending_reservation"] = pending

            return (
                SwaigFunctionResult(f"Thank you, {name}. How many guests will be joining us?")
                .update_global_data(global_data)
            )

        # ── Set Party Size ───────────────────────────────────────────────
        @self.tool(
            name="set_party_size",
            description="Record the number of guests for the reservation. After setting party size, ask for date.",
            parameters={
                "type": "object",
                "properties": {
                    "party_size": {
                        "type": "integer",
                        "description": "Number of guests",
                        "minimum": 1,
                        "maximum": MAX_PARTY_SIZE
                    }
                },
                "required": ["party_size"]
            }
        )
        def set_party_size(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            party_size = args.get("party_size", 2)
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            pending = global_data.get("pending_reservation", {})

            if party_size > MAX_PARTY_SIZE:
                return SwaigFunctionResult(
                    f"I'm sorry, we can only accommodate parties up to {MAX_PARTY_SIZE}. "
                    "For larger groups, please call us directly."
                )

            pending["party_size"] = party_size
            global_data["pending_reservation"] = pending

            return (
                SwaigFunctionResult(f"Party of {party_size}, got it. What date would you like to dine with us?")
                .update_global_data(global_data)
            )

        # ── Set Reservation Date ─────────────────────────────────────────
        @self.tool(
            name="set_reservation_date",
            description="Record the date for the reservation. Convert natural language like 'tomorrow', 'next Friday', 'January 5th' to YYYY-MM-DD format before calling. After setting date, ask for time.",
            parameters={
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "The date in YYYY-MM-DD format (e.g., 2025-01-15). Convert 'tomorrow' to actual date."
                    }
                },
                "required": ["date"]
            }
        )
        def set_reservation_date(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            date = args.get("date", "")
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            pending = global_data.get("pending_reservation", {})

            pending["date"] = date
            global_data["pending_reservation"] = pending

            available_slots = []
            for slot in TIME_SLOTS:
                avail = self.get_slot_availability(date, slot)
                if avail["available"]:
                    available_slots.append(slot)

            if not available_slots:
                return (
                    SwaigFunctionResult(
                        f"I'm sorry, we're fully booked on {date}. Would you like to try a different date?"
                    )
                    .update_global_data(global_data)
                )

            slots_display = ", ".join(available_slots)
            return (
                SwaigFunctionResult(
                    f"We have availability on {date}. "
                    f"Available times are: {slots_display}. What time would you prefer?"
                )
                .update_global_data(global_data)
            )

        # ── Set Reservation Time ─────────────────────────────────────────
        @self.tool(
            name="set_reservation_time",
            description="Record the time slot for the reservation. Convert '7pm' to '19:00' format. After setting time, ask for phone number.",
            parameters={
                "type": "object",
                "properties": {
                    "time": {
                        "type": "string",
                        "description": "The time slot in 24h format: 17:00, 18:00, 19:00, 20:00, or 21:00",
                        "enum": TIME_SLOTS
                    }
                },
                "required": ["time"]
            }
        )
        def set_reservation_time(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            time_slot = args.get("time", "")
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            pending = global_data.get("pending_reservation", {})
            date = pending.get("date", "")

            if time_slot not in TIME_SLOTS:
                return SwaigFunctionResult(
                    f"I'm sorry, that's not a valid time slot. "
                    f"We have openings at: {', '.join(TIME_SLOTS)}."
                )

            avail = self.get_slot_availability(date, time_slot)
            if not avail["available"]:
                alternatives = [s for s in TIME_SLOTS if self.get_slot_availability(date, s)["available"]]
                if alternatives:
                    return SwaigFunctionResult(
                        f"I'm sorry, {time_slot} is fully booked. "
                        f"We have availability at: {', '.join(alternatives)}. Would you like one of those?"
                    )
                else:
                    return SwaigFunctionResult(
                        f"I'm sorry, we're fully booked on {date}. Would you like to try a different date?"
                    )

            pending["time"] = time_slot
            global_data["pending_reservation"] = pending

            return (
                SwaigFunctionResult(f"Great, {time_slot} is available! May I have a phone number for the reservation?")
                .update_global_data(global_data)
            )

        # ── Set Phone Number ─────────────────────────────────────────────
        @self.tool(
            name="set_phone_number",
            description="Record the phone number for the reservation. After setting phone, ask about special requests.",
            parameters={
                "type": "object",
                "properties": {
                    "phone": {
                        "type": "string",
                        "description": "The phone number for the reservation in e.164 format"
                    }
                },
                "required": ["phone"]
            }
        )
        def set_phone_number(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            phone = args.get("phone", "")
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            pending = global_data.get("pending_reservation", {})

            pending["phone"] = phone
            global_data["pending_reservation"] = pending

            return (
                SwaigFunctionResult(
                    "Perfect! Any special requests or occasions we should know about? "
                    "For example, a birthday, anniversary, dietary restrictions, or seating preferences?"
                )
                .update_global_data(global_data)
            )

        # ── Set Special Requests ─────────────────────────────────────────
        @self.tool(
            name="set_special_requests",
            description="Record any special requests for the reservation. Call this even if customer says 'none' or 'no'. This completes the collection and shows confirmation.",
            parameters={
                "type": "object",
                "properties": {
                    "requests": {
                        "type": "string",
                        "description": "Special requests or notes. Use empty string if none."
                    }
                },
                "required": []
            }
        )
        def set_special_requests(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            requests = args.get("requests", "")
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            pending = global_data.get("pending_reservation", {})

            pending["special_requests"] = requests if requests else ""
            global_data["pending_reservation"] = pending

            name = pending.get("name", "Guest")
            party_size = pending.get("party_size", 0)
            date = pending.get("date", "")
            time_slot = pending.get("time", "")
            phone = pending.get("phone", "")

            summary = (
                f"Let me confirm your reservation: "
                f"{name}, party of {party_size}, on {date} at {time_slot}. "
                f"Phone: {phone}."
            )
            if requests:
                summary += f" Special requests: {requests}."
            summary += " Is this correct?"

            return (
                SwaigFunctionResult(summary)
                .swml_change_context("confirmation")
                .update_global_data(global_data)
            )

        # ── Check Availability ───────────────────────────────────────────
        @self.tool(
            name="check_availability",
            description="Check availability for a specific date and time.",
            parameters={
                "type": "object",
                "properties": {
                    "date": {
                        "type": "string",
                        "description": "The date to check (YYYY-MM-DD)"
                    },
                    "time": {
                        "type": "string",
                        "description": "The time slot to check (optional)",
                        "enum": TIME_SLOTS
                    }
                },
                "required": ["date"]
            }
        )
        def check_availability(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            date = args.get("date", "")
            time_slot = args.get("time")

            if time_slot:
                avail = self.get_slot_availability(date, time_slot)
                if avail["available"]:
                    return SwaigFunctionResult(
                        f"Yes, {time_slot} on {date} is available with {avail['remaining']} spots remaining."
                    )
                else:
                    return SwaigFunctionResult(
                        f"I'm sorry, {time_slot} on {date} is fully booked."
                    )
            else:
                available_slots = []
                for slot in TIME_SLOTS:
                    avail = self.get_slot_availability(date, slot)
                    if avail["available"]:
                        available_slots.append(f"{slot} ({avail['remaining']} spots)")

                if available_slots:
                    return SwaigFunctionResult(
                        f"On {date}, we have availability at: {', '.join(available_slots)}."
                    )
                else:
                    return SwaigFunctionResult(
                        f"I'm sorry, we're fully booked on {date}."
                    )

        # ── Confirm Reservation ──────────────────────────────────────────
        @self.tool(
            name="confirm_reservation",
            description="Finalize and confirm the reservation."
        )
        def confirm_reservation(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            pending = global_data.get("pending_reservation", {})

            required = ["name", "party_size", "date", "time", "phone"]
            missing = [f for f in required if not pending.get(f)]
            if missing:
                return SwaigFunctionResult(
                    f"I'm missing some information: {', '.join(missing)}. Let's go back and complete those."
                )

            avail = self.get_slot_availability(pending["date"], pending["time"])
            if not avail["available"]:
                return SwaigFunctionResult(
                    "I'm sorry, that time slot was just taken. Let me check what else is available."
                )

            confirmation_number = self.generate_confirmation_number()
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

            global_data["pending_reservation"] = {}
            global_data["last_reservation_id"] = confirmation_number

            spoken_number = self.say_digits(confirmation_number)
            result = SwaigFunctionResult(
                f"Your reservation is confirmed! "
                f"{pending['name']}, party of {pending['party_size']}, "
                f"on {pending['date']} at {pending['time']}. "
                f"Your confirmation number is {spoken_number}. We look forward to seeing you!"
            )
            result.update_global_data(global_data)

            result.swml_user_event({
                "type": "reservation_confirmed",
                "reservation": reservation
            })

            return result

        # ── Lookup Reservation ───────────────────────────────────────────
        @self.tool(
            name="lookup_reservation",
            description="Look up an existing reservation by phone number or name.",
            parameters={
                "type": "object",
                "properties": {
                    "phone": {
                        "type": "string",
                        "description": "Phone number to search"
                    },
                    "name": {
                        "type": "string",
                        "description": "Name to search"
                    }
                },
                "required": []
            }
        )
        def lookup_reservation(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            phone = args.get("phone", "")
            name = args.get("name", "")
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})

            if not phone and not name:
                return (
                    SwaigFunctionResult(
                        "I can look up your reservation by phone number or name. Which would you like to provide?"
                    )
                    .swml_change_context("manage")
                )

            matches = []
            for res_id, res in self.reservations.items():
                if res["status"] != "confirmed":
                    continue
                if phone and phone in res.get("phone", ""):
                    matches.append(res)
                elif name and name.lower() in res.get("name", "").lower():
                    matches.append(res)

            if not matches:
                return SwaigFunctionResult(
                    "I couldn't find a reservation with that information. "
                    "Would you like to try different details or make a new reservation?"
                )

            if len(matches) == 1:
                res = matches[0]
                global_data["found_reservation_id"] = res["id"]
                return (
                    SwaigFunctionResult(
                        f"I found your reservation: {res['name']}, party of {res['party_size']}, "
                        f"on {res['date']} at {res['time']}. "
                        "Would you like to modify or cancel this reservation?"
                    )
                    .swml_change_context("manage")
                    .update_global_data(global_data)
                )

            res_list = "; ".join(
                f"{r['name']} on {r['date']} at {r['time']}"
                for r in matches[:3]
            )
            return SwaigFunctionResult(
                f"I found multiple reservations: {res_list}. "
                "Could you provide more details to help me find the right one?"
            )

        # ── Modify Reservation ───────────────────────────────────────────
        @self.tool(
            name="modify_reservation",
            description="Modify an existing reservation.",
            parameters={
                "type": "object",
                "properties": {
                    "party_size": {"type": "integer", "description": "New party size"},
                    "date": {"type": "string", "description": "New date (YYYY-MM-DD)"},
                    "time": {"type": "string", "description": "New time slot", "enum": TIME_SLOTS},
                    "special_requests": {"type": "string", "description": "Updated special requests"}
                },
                "required": []
            }
        )
        def modify_reservation(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            res_id = global_data.get("found_reservation_id")

            if not res_id or res_id not in self.reservations:
                return SwaigFunctionResult(
                    "I need to look up your reservation first. "
                    "Can you provide your phone number or name?"
                )

            res = self.reservations[res_id]
            old_date = res["date"]
            old_time = res["time"]

            new_date = args.get("date", old_date)
            new_time = args.get("time", old_time)

            if new_date != old_date or new_time != old_time:
                avail = self.get_slot_availability(new_date, new_time)
                if not avail["available"]:
                    return SwaigFunctionResult(
                        f"I'm sorry, {new_time} on {new_date} is not available. "
                        "Would you like to try a different time?"
                    )
                self.release_slot(old_date, old_time, res_id)
                self.book_slot(new_date, new_time, res_id)
                res["date"] = new_date
                res["time"] = new_time

            if "party_size" in args:
                res["party_size"] = args["party_size"]
            if "special_requests" in args:
                res["special_requests"] = args["special_requests"]

            result = SwaigFunctionResult(
                f"Your reservation has been updated: {res['name']}, party of {res['party_size']}, "
                f"on {res['date']} at {res['time']}. Is there anything else?"
            )
            result.swml_user_event({
                "type": "reservation_modified",
                "reservation": res
            })
            return result

        # ── Cancel Existing Reservation ──────────────────────────────────
        @self.tool(
            name="cancel_existing_reservation",
            description="Cancel an existing reservation."
        )
        def cancel_existing_reservation(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            raw_data = raw_data or {}
            global_data = raw_data.get("global_data", {})
            res_id = global_data.get("found_reservation_id")

            if not res_id or res_id not in self.reservations:
                return SwaigFunctionResult(
                    "I need to look up your reservation first. "
                    "Can you provide your phone number or name?"
                )

            res = self.reservations[res_id]
            res["status"] = "cancelled"
            self.release_slot(res["date"], res["time"], res_id)

            global_data["found_reservation_id"] = None

            result = SwaigFunctionResult(
                f"Your reservation for {res['name']} on {res['date']} at {res['time']} "
                "has been cancelled. Is there anything else I can help with?"
            )
            result.update_global_data(global_data)
            result.swml_user_event({
                "type": "reservation_cancelled",
                "reservation_id": res_id
            })
            result.swml_change_context("greeting")
            return result

        # ── Cancel Flow (return to greeting) ─────────────────────────────
        @self.tool(
            name="cancel_flow",
            description="Cancel the current action and return to the main menu."
        )
        def cancel_flow(args: dict, raw_data: dict = None) -> SwaigFunctionResult:
            return (
                SwaigFunctionResult(
                    "No problem! Is there anything else I can help you with?"
                )
                .swml_change_context("greeting")
                .update_global_data({"pending_reservation": {}, "found_reservation_id": None})
            )
