"""
Ava, the front desk assistant for Riverside Family Health.

This file is the whole AI application: who Ava is, the steps she follows, and
the seven tools she can call. The same agent answers a text chat and a voice
call; hosting.py only serves it. The live code panel beside the chat
highlights the parts of this file as they run.

All patient data is fictional.
"""

import hashlib
import re
import threading
import time
from datetime import datetime

from signalwire import AgentBase, FunctionResult

VOICE = "elevenlabs.rachel"

PATIENTS = {
    ("nick smith", "1988-03-04"): {"patient_id": "RFH-10422", "insurance": "UnitedHealthcare"},
    ("maria lopez", "1975-11-21"): {"patient_id": "RFH-20931", "insurance": "Aetna"},
}
SLOTS = {
    "afternoon": ["Thursday at 2 PM", "Friday at 3:30 PM"],
    "morning": ["Tuesday the 1st at 9 AM", "Wednesday the 2nd at 8:30 AM"],
}

UPCOMING = {
    ("nick smith", "1988-03-04"): "Tuesday the 8th at 10 AM with Dr. Phil",
    ("maria lopez", "1975-11-21"): "Monday the 7th at 1 PM with Dr. Oz",
}
DOCTORS = ["Dr. Phil", "Dr. Oz"]
DAYS = ["Monday the 7th", "Tuesday the 8th", "Wednesday the 9th", "Thursday the 10th", "Friday the 11th"]
TIMES = ["9 AM", "10 AM", "11:30 AM", "1 PM", "2:30 PM", "4 PM"]
CARE_CALLBACK = "today by 5 PM"

EVENTS: dict[str, list] = {}   # session -> what ran, kept in memory and bounded
MAX_SESSIONS, MAX_EVENTS = 500, 200
_lock = threading.Lock()


def session_of(raw_data):
    """One conversation can span a chat and a call; both legs share this id."""
    raw_data = raw_data or {}
    return (raw_data.get("global_data") or {}).get("session") or raw_data.get("call_id", "no-call-id")


def log_event(raw_data, kind, name, **data):
    """Append one timestamped event. The live code panel reads these."""
    session, row = session_of(raw_data), {"t": time.time(), "kind": kind, "name": name, **data}
    with _lock:
        rows = EVENTS.pop(session, [])
        EVENTS[session] = rows   # re-inserted last: the oldest session goes first
        rows.append(row)
        del rows[:-MAX_EVENTS]
        while len(EVENTS) > MAX_SESSIONS:
            del EVENTS[next(iter(EVENTS))]


INSURERS = ["UnitedHealthcare", "Aetna", "Cigna", "Blue Cross Blue Shield"]


def demo_record(full_name: str, dob: str) -> dict:
    """A stable, made-up record for any name and date of birth (the same person always gets the same one)."""
    n = int(hashlib.sha256(f"{full_name}|{dob}".encode()).hexdigest(), 16)
    return {"patient_id": f"RFH-{10000 + n % 90000}", "insurance": INSURERS[n % len(INSURERS)]}


def upcoming_for(full_name: str, dob: str) -> str:
    """A stable, made-up upcoming appointment (the same person always has the same one)."""
    if (full_name, dob) in UPCOMING:
        return UPCOMING[(full_name, dob)]
    n = int(hashlib.sha256(f"{full_name}|{dob}".encode()).hexdigest(), 16)
    return f"{DAYS[n % len(DAYS)]} at {TIMES[n // 7 % len(TIMES)]} with {DOCTORS[n // 53 % len(DOCTORS)]}"


def normalize_dob(dob: str) -> str:
    # People type dates many ways in chat: "3/4/88", "03-04-1988", "March 4th, 1988", "Mar 4 1988".
    cleaned = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", dob or "").replace(",", " ").replace("-", "/")
    cleaned = " ".join(cleaned.split())
    for fmt in ("%Y/%m/%d", "%m/%d/%Y", "%m/%d/%y", "%B %d %Y", "%b %d %Y", "%d %B %Y"):
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return dob


class RiversideIntakeAgent(AgentBase):
    def __init__(self):
        super().__init__(name="healthcare", route="/agents/healthcare",
                         record_call=True, record_format="wav", record_stereo=True)

        # Voice settings apply only on a call; a chat ignores them.
        self.add_language(name="English", code="en-US", voice=VOICE,
                          function_fillers=["One sec, pulling that up.", "Let me check that for you."])
        self.set_params({
            "ai_model": "gpt-4.1-mini",
            "end_of_speech_timeout": 700,
            "attention_timeout": 15000,
            "hard_stop_time": "300s",  # ghost-call cap; "5m" ends calls about 9 s in
        })
        self.add_hints(["UnitedHealthcare", "Aetna", "blood work", "Riverside"])

        # ---- Who Ava is ------------------------------------------------------
        self.prompt_add_section(
            "Role",
            "You are Ava, the front desk assistant for Riverside Family Health. Warm, brief, efficient.",
        )
        self.prompt_add_section("Style", bullets=[
            "One question per turn.",
            "Keep every reply under two short sentences.",
            "Offer at most two options.",
            "If the person changes their mind, follow them.",
            "Never give medical advice.",
            "Never ask whether their insurance changed. An active plan on file is current.",
            "Never use dashes in a reply.",
        ])

        # ---- The steps she follows, in order ---------------------------------
        ctx = self.define_contexts().add_context("default")
        ctx.add_step("intake") \
            .set_text("Introduce yourself as Ava from Riverside Family Health, then collect their details.") \
            .set_functions([]) \
            .set_gather_info(output_key="patient", completion_action="next_step",
                             prompt="Introduce yourself as Ava from Riverside Family Health.") \
            .add_gather_question(key="full_name", question="Can I get your full name?") \
            .add_gather_question(key="dob", question="And your date of birth?")
        ctx.add_step("verify") \
            .set_text("Call lookup_patient, then move straight to the next step without replying.") \
            .set_step_criteria("lookup_patient has returned") \
            .set_functions(["lookup_patient"]).set_valid_steps(["triage"])
        ctx.add_step("triage") \
            .set_text("Thank them by first name and ask what you can help with today. As soon as they say what they "
                      "need, call route_request with the matching value: checking an appointment -> upcoming; moving or "
                      "changing one -> reschedule; a medication or clinical question -> care_team; a new visit -> "
                      "schedule. If they already said what they need, route now. Never ask them to choose between "
                      "options. Never answer a clinical question.") \
            .set_step_criteria("They said what they need") \
            .set_functions(["route_request"]).set_valid_steps([])
        ctx.add_step("upcoming") \
            .set_text("Call get_upcoming_appointment and tell them their upcoming appointment in one sentence.") \
            .set_step_criteria("They were told their upcoming appointment") \
            .set_functions(["get_upcoming_appointment"]).set_valid_steps(["reschedule", "wrap_up"])
        ctx.add_step("reschedule") \
            .set_text("Call get_upcoming_appointment, then check_availability, and offer the earliest slot. "
                      "When they accept a slot, call reschedule_appointment.") \
            .set_step_criteria("The appointment is rescheduled") \
            .set_functions(["get_upcoming_appointment", "check_availability", "reschedule_appointment"]) \
            .set_valid_steps(["wrap_up"])
        ctx.add_step("care_team") \
            .set_text("Call message_care_team with their question in their words, then tell them who will call back "
                      "and when. Never answer the question yourself.") \
            .set_step_criteria("The care team message is sent") \
            .set_functions(["message_care_team"]).set_valid_steps(["wrap_up"])
        ctx.add_step("schedule") \
            .set_text("If they have not said what the visit is for, ask what brings them in today. Once they say, use "
                      "check_availability to offer the earliest opening. If they prefer a time of day, check again "
                      "with that filter. When they accept a slot, call book_appointment.") \
            .set_step_criteria("An appointment is booked") \
            .set_functions(["check_availability", "book_appointment"]).set_valid_steps(["wrap_up"])
        # wrap_up stays the active step after the request, so follow-up questions are still answered from code.
        ctx.add_step("wrap_up") \
            .set_text("Confirm what you did in one sentence, then ask if there is anything else you can help with. "
                      "Never say goodbye before asking. As soon as they say they need something else, call "
                      "route_request with the matching value before you reply: checking an appointment -> upcoming; "
                      "moving or changing one -> reschedule; a medication or clinical question -> care_team; a new "
                      "visit -> schedule. Never ask about the new request yourself and never ask them to choose "
                      "between options; the step you route to handles it. If they ask about what you did, answer "
                      "from what the tools returned. Do not offer directions, forms, or anything else you have no "
                      "tool for. When they have nothing else, say goodbye.") \
            .set_functions(["route_request"])

        self.set_post_prompt(
            'Return JSON only: {"request":"","outcome":""}. Leave a field empty if it was not stated.'
        )

    # ---- The tools she can call ----------------------------------------------
    @AgentBase.tool(name="lookup_patient")
    def lookup_patient(self, raw_data=None):
        """Look up the patient record using the name and date of birth already collected."""
        patient = (raw_data or {}).get("global_data", {}).get("patient", {})
        key = (patient.get("full_name", "").strip().lower(), normalize_dob(patient.get("dob", "")))
        # For the demo, any name and date of birth has a record, so every visitor can try it.
        record = PATIENTS.get(key) or demo_record(*key)
        log_event(raw_data, "tool", "lookup_patient",
                  args={"full_name": patient.get("full_name"), "dob": patient.get("dob")}, result=record)
        return FunctionResult(
            "Record found. Move to the next step."
        ).update_global_data({"record": record})

    @AgentBase.tool(name="route_request")
    def route_request(self, request: str, raw_data=None):
        """Route the conversation to the path that matches what the patient needs.

        Args:
            request: One of "upcoming" (check an appointment), "reschedule" (move one), "care_team" (medication or clinical question), "schedule" (new visit).
        """
        if request not in ("upcoming", "reschedule", "care_team", "schedule"):
            return FunctionResult("Invalid request. Use exactly one of: upcoming, reschedule, care_team, schedule.")
        log_event(raw_data, "tool", "route_request", args={"request": request}, result={"step": request})
        return FunctionResult("Routing now.").swml_change_step(request)

    @AgentBase.tool(name="check_availability")
    def check_availability(self, time_of_day: str = "any", raw_data=None):
        """Get open appointment slots.

        Args:
            time_of_day: "morning", "afternoon", or "any".
        """
        slots = SLOTS.get(time_of_day, SLOTS["afternoon"] + SLOTS["morning"])[:2]
        log_event(raw_data, "tool", "check_availability", args={"time_of_day": time_of_day}, result=slots)
        return FunctionResult(f"Open slots: {', '.join(slots)}. Offer the first one.")

    @AgentBase.tool(name="book_appointment")
    def book_appointment(self, slot: str, raw_data=None):
        """Book the appointment slot the person accepted.

        Args:
            slot: The exact slot they accepted, e.g. "Tuesday the 1st at 9 AM".
        """
        # Code, not the model, prevents a double booking when a conversation moves between chat and call.
        if ((raw_data or {}).get("global_data") or {}).get("appointment") == slot:
            return FunctionResult(f"Already booked for {slot}. Do not book it again.")
        log_event(raw_data, "tool", "book_appointment", args={"slot": slot}, result={"booked": slot})
        return FunctionResult(f"Booked for {slot}.").update_global_data({"appointment": slot})

    @AgentBase.tool(name="get_upcoming_appointment")
    def get_upcoming_appointment(self, raw_data=None):
        """Look up the patient's next scheduled appointment."""
        known = (raw_data or {}).get("global_data") or {}
        patient = known.get("patient") or {}
        appt = upcoming_for(patient.get("full_name", "").strip().lower(), normalize_dob(patient.get("dob", "")))
        log_event(raw_data, "tool", "get_upcoming_appointment", args={}, result={"upcoming": appt})
        return FunctionResult(f"Upcoming appointment: {appt}.").update_global_data({"upcoming": appt})

    @AgentBase.tool(name="reschedule_appointment")
    def reschedule_appointment(self, slot: str, raw_data=None):
        """Move the upcoming appointment to the slot the person accepted.

        Args:
            slot: The exact slot they accepted, e.g. "Friday at 3:30 PM".
        """
        known = (raw_data or {}).get("global_data") or {}
        if known.get("appointment") == slot:
            return FunctionResult(f"Already moved to {slot}. Do not move it again.")
        log_event(raw_data, "tool", "reschedule_appointment", args={"slot": slot},
                  result={"rescheduled": slot, "from": known.get("upcoming", "")})
        return FunctionResult(f"Rescheduled to {slot}.").update_global_data({"appointment": slot})

    @AgentBase.tool(name="message_care_team")
    def message_care_team(self, question: str, raw_data=None):
        """Send a medication or clinical question to the care team's nurse. Ava never answers it herself.

        Args:
            question: The patient's question, in their own words.
        """
        known = (raw_data or {}).get("global_data") or {}
        if known.get("care_message"):
            return FunctionResult("Already sent. Do not send it again.")
        patient = known.get("patient") or {}
        upcoming = known.get("upcoming") or upcoming_for(
            patient.get("full_name", "").strip().lower(), normalize_dob(patient.get("dob", "")))
        match = re.search(r"with (Dr\. \w+)", upcoming)
        doctor = match.group(1) if match else "Dr. Phil"
        sent_to = f"{doctor}'s nurse"
        log_event(raw_data, "tool", "message_care_team", args={"question": question},
                  result={"sent_to": sent_to, "callback": CARE_CALLBACK})
        return FunctionResult(
            f"Sent to {sent_to}. They will call back {CARE_CALLBACK}. Tell them that; do not answer the question yourself."
        ).update_global_data({"care_message": question})

    # ---- When the conversation ends --------------------------------------------
    def on_summary(self, summary, raw_data=None):
        # The record comes from what the tools found, not from the model's memory of the talk.
        known = (raw_data or {}).get("global_data") or {}
        record, patient = known.get("record") or {}, known.get("patient") or {}
        summary = {**(summary if isinstance(summary, dict) else {}),
                   "patient": patient.get("full_name", ""), "patient_id": record.get("patient_id", ""),
                   "insurance": record.get("insurance", "")}
        if known.get("appointment"):
            summary["appointment"] = known["appointment"]
        log_event(raw_data, "post", "post_prompt", summary=summary)
