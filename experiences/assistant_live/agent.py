"""Shared live assistant: a real, callable personal-assistant agent used as
the click-to-call backend for both the Personal Assistant and Veronica
showcase pages (experiences/registry.py keys "assistant" and "veronica" stay
scripted-replay spotlights -- this is the one real agent behind their new
"Call the assistant" buttons). Loosely modeled on
docs/signalwire-demos/personal-assistant/agent.py (Ethan), trimmed to a
self-contained voice-only agent with a few genuine, in-memory SWAIG tools so
the governance console shows real tool activity during a call."""
import time
from datetime import datetime, timedelta

from signalwire import AgentBase, SwaigFunctionResult

from experiences.common import ShowcaseAgentMixin

# A handful of open slots over the next few days, regenerated on agent
# construction (see __init__) so "today"/"tomorrow" always look current.
_SLOT_HOURS = ["10:00 AM", "1:00 PM", "3:30 PM"]


def _default_slots() -> dict:
    slots = {}
    for offset in (1, 2, 3):
        day = (datetime.now() + timedelta(days=offset)).strftime("%A, %B %-d")
        slots[day] = list(_SLOT_HOURS)
    return slots


class AssistantLiveAgent(ShowcaseAgentMixin, AgentBase):
    """Ethan, a small-business personal assistant. Voice-only, one shared
    instance answers every call; all state (messages, bookings) lives in
    memory on the instance and resets on restart -- there is no external
    calendar or inbox behind this, unlike the real personal-assistant demo
    this is modeled on."""

    def __init__(self):
        super().__init__(name="assistant_live", route="/agents/assistant_live")
        self.messages: list[dict] = []
        self.bookings: list[dict] = []
        self.availability = _default_slots()
        self._setup_prompts()
        self._setup_tools()
        self.add_language(name="English", code="en-US", voice="elevenlabs.adam")
        self.add_hints(["Ethan", "assistant", "appointment", "callback"])
        self.showcase_setup()

    def _setup_prompts(self):
        self.prompt_add_section(
            "Personality",
            "You are Ethan, a warm and efficient personal assistant for a "
            "small design studio. You answer the phone for the owner. Keep "
            "answers short and conversational, two or three sentences before "
            "pausing for the caller.")
        self.prompt_add_section(
            "What you do",
            "You can check appointment availability and book a slot, take a "
            "message for the owner when they are unavailable, or schedule a "
            "callback at a time that works for the caller. Always confirm "
            "details back to the caller before calling a tool that commits "
            "them, such as booking a slot or logging a message.")
        self.prompt_add_section(
            "Style",
            "This is a live demo of a governed voice AI agent: every action "
            "you take (booking, message, callback) is a real tool call that "
            "the showcase page displays on screen as it happens.")
        self.set_post_prompt(
            "Return a JSON object summarizing this call with keys: "
            "summary (2 sentences), caller_name, intent, "
            "booked_slot (or null), message_taken (boolean).")

    def _setup_tools(self):
        @self.tool(
            name="check_availability",
            description="Check open appointment slots for a given day, or "
                        "list every day with openings if no day is given.",
            parameters={"type": "object", "properties": {
                "day": {"type": "string",
                        "description": "Day to check, e.g. 'Thursday, June 5'. "
                                       "Leave blank to see all open days."}},
                "required": []})
        def check_availability(args, raw_data):
            day = (args.get("day") or "").strip()
            if day and day in self.availability:
                slots = self.availability[day]
                text = (f"On {day} I have {', '.join(slots)} open."
                        if slots else f"{day} is fully booked.")
            else:
                open_days = {d: s for d, s in self.availability.items() if s}
                if not open_days:
                    text = "I don't have any openings in the next few days."
                else:
                    text = "; ".join(f"{d}: {', '.join(s)}" for d, s in open_days.items())
            result = SwaigFunctionResult(text)
            result.swml_user_event({"type": "availability_checked", "day": day or "all",
                                    "timestamp": time.strftime("%H:%M:%S")})
            return result

        @self.tool(
            name="book_appointment",
            description="Book an open appointment slot for the caller. Only "
                        "call after confirming day, time, and the caller's name.",
            parameters={"type": "object", "properties": {
                "day": {"type": "string", "description": "Day of the slot"},
                "time": {"type": "string", "description": "Time of the slot"},
                "caller_name": {"type": "string"}},
                "required": ["day", "time", "caller_name"]})
        def book_appointment(args, raw_data):
            day = (args.get("day") or "").strip()
            slot = (args.get("time") or "").strip()
            name = (args.get("caller_name") or "").strip()
            slots = self.availability.get(day)
            if not slots or slot not in slots:
                result = SwaigFunctionResult(
                    f"That slot is not open anymore. Here's what's left: "
                    f"{', '.join(slots) if slots else 'nothing that day.'}")
                result.swml_user_event({"type": "booking_failed", "day": day, "time": slot})
                return result
            slots.remove(slot)
            booking = {"day": day, "time": slot, "caller_name": name,
                       "created_at": datetime.utcnow().isoformat()}
            self.bookings.append(booking)
            result = SwaigFunctionResult(f"You're booked for {slot} on {day}, {name}.")
            result.swml_user_event({"type": "appointment_booked", "booking": booking})
            return result

        @self.tool(
            name="take_message",
            description="Take a message for the owner when the caller cannot "
                        "reach them directly.",
            parameters={"type": "object", "properties": {
                "caller_name": {"type": "string"},
                "phone": {"type": "string"},
                "message": {"type": "string"},
                "urgency": {"type": "string", "enum": ["low", "normal", "high"]}},
                "required": ["caller_name", "message"]})
        def take_message(args, raw_data):
            note = {
                "caller_name": (args.get("caller_name") or "").strip(),
                "phone": (args.get("phone") or "").strip(),
                "message": (args.get("message") or "").strip(),
                "urgency": args.get("urgency") or "normal",
                "taken_at": datetime.utcnow().isoformat(),
            }
            self.messages.append(note)
            result = SwaigFunctionResult(
                f"Got it, {note['caller_name']}. I'll pass that along.")
            result.swml_user_event({"type": "message_taken", "message": note})
            return result

        @self.tool(
            name="schedule_callback",
            description="Schedule a callback from the owner at a time the "
                        "caller proposes, when a message alone is not enough.",
            parameters={"type": "object", "properties": {
                "caller_name": {"type": "string"},
                "phone": {"type": "string"},
                "preferred_time": {"type": "string",
                                    "description": "When the caller wants the callback"}},
                "required": ["caller_name", "phone", "preferred_time"]})
        def schedule_callback(args, raw_data):
            callback = {
                "caller_name": (args.get("caller_name") or "").strip(),
                "phone": (args.get("phone") or "").strip(),
                "preferred_time": (args.get("preferred_time") or "").strip(),
                "scheduled_at": datetime.utcnow().isoformat(),
            }
            self.messages.append({**callback, "message": "(callback request)",
                                   "urgency": "normal", "taken_at": callback["scheduled_at"]})
            result = SwaigFunctionResult(
                f"I'll have the owner call you back at {callback['preferred_time']}.")
            result.swml_user_event({"type": "callback_scheduled", "callback": callback})
            return result

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)
