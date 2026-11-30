"""Volt Electric — Inbound Voice AI Agent (Showcase port, mock mode only).

Ported from signalwire-demos/utility. The contexts/steps state machine and
the 14 inbound SWAIG tools are unchanged; this is the mock-data-only inbound
agent with the outbound/scheduler/Lambda machinery removed and utility_client
calls replaced with direct calls into the local mock_utility module.
"""

from signalwire import AgentBase
from signalwire.core.function_result import SwaigFunctionResult

from experiences.common import ShowcaseAgentMixin
from experiences.utility import mock_utility, mock_utility_db, state_store

COMPANY_NAME = "Volt Electric"


class VoltElectricAgent(ShowcaseAgentMixin, AgentBase):
    """Volt Electric inbound voice agent — billing, outages, and service requests."""

    def __init__(self):
        super().__init__(name="utility", route="/agents/utility")

        mock_utility_db.ensure_db()  # creates + seeds the mock SQLite on first boot

        # Personality
        self.prompt_add_section("Personality",
            f"You are a friendly, professional customer service agent for {COMPANY_NAME}, "
            "an electric utility company. You help customers with billing, payments, outage reporting, "
            "outage status checks, service requests (start/stop/move), and usage inquiries. "
            "Always be polite, clear, and concise."
        )

        # Voice behavior rules
        self.prompt_add_section("Rules", body="", bullets=[
            "This is a PHONE CALL. Keep every response to 1-2 short sentences.",
            "Say dollar amounts clearly: 'one hundred forty two dollars and fifty cents' not '$142.50'.",
            "Say dates naturally: 'March 6th' not '2026-03-06'.",
            "Never read internal IDs like customer_id or bill_id to the caller.",
            "NEVER share other customers' information.",
            "NEVER skip PIN verification.",
            "If global_data.pin_verified is true, the customer's identity has already been verified — do NOT ask for their PIN again.",
            "Always ask 'Is there anything else I can help you with?' before ending.",
            "If you cannot help with something, offer to transfer to a human representative.",
        ])

        # Speech / attention timeouts
        self.set_params({
            "end_of_speech_timeout": 700,
            "attention_timeout": 20000,
        })

        # Voice
        self.add_language(name="English", code="en-US", voice="azure.en-US-AvaNeural")
        self.add_hints([
            "pay bill", "payment", "balance", "outage", "power out",
            "start service", "stop service", "move service", "transfer",
            "usage", "how much", "Volt Electric",
        ])

        # Post-prompt
        self.set_post_prompt(
            "Summarize the conversation including: customer name and account number (if identified), "
            "intent/reason for calling, actions taken, outcome, and any follow-up needed."
        )

        # State machine
        self._define_state_machine()

        # SWAIG tools
        self._define_tools()

        # Per-call dynamic config
        self.set_dynamic_config_callback(self._per_call_config)

        self.showcase_setup()

    def on_swml_request(self, request_data, callback_path, request=None):
        self.record_call_start(request_data)
        return super().on_swml_request(request_data, callback_path, request)

    # ── State Machine ──────────────────────────────────────────────

    def _define_state_machine(self):
        """Define conversation contexts and steps.

        Step definition order matters for gather_info steps with
        completion_action='next_step'.
        """
        contexts = self.define_contexts()
        ctx = contexts.add_context("default")

        # GREETING — bare shell; _per_call_config customizes per caller
        greeting = ctx.add_step("greeting")
        greeting.add_section("Task", "Welcome the caller to Volt Electric.")
        greeting.set_functions("none")
        greeting.set_valid_steps(["collect_account", "verify_pin"])

        # ── Unknown Caller: Collect Account Number ─────────────────

        ctx.add_step("collect_account") \
            .set_text("Collect the customer's account number.") \
            .set_functions("none") \
            .set_gather_info(
                output_key="account_answers",
                completion_action="next_step",
                prompt="Ask the customer for their Volt Electric account number. "
                       "The format is VE followed by a dash and five digits, like VE-10100.",
            ) \
            .add_gather_question(
                "account_number",
                "Could you please provide your Volt Electric account number?",
                confirm=True,
                prompt="Accept the account number. Format as VE-XXXXX (uppercase, with dash).",
            ) \
            .set_valid_steps(["lookup_account"])

        lookup_step = ctx.add_step("lookup_account")
        lookup_step.add_section("Task", "Look up the account and then ask for PIN verification.")
        lookup_step.set_functions(["lookup_customer"])
        lookup_step.set_step_criteria("Customer account has been found and PIN verification requested.")
        lookup_step.set_valid_steps(["verify_pin", "collect_account"])

        # ── PIN Verification ───────────────────────────────────────

        ctx.add_step("verify_pin") \
            .set_text("Verify the customer's identity with their 4-digit PIN.") \
            .set_functions("none") \
            .set_gather_info(
                output_key="pin_answers",
                completion_action="next_step",
                prompt="Ask the customer for their 4-digit security PIN to verify their identity.",
            ) \
            .add_gather_question(
                "pin",
                "For security, could you please provide your 4-digit PIN?",
                prompt="Accept a 4-digit number.",
            ) \
            .set_valid_steps(["validate_pin_step"])

        validate_step = ctx.add_step("validate_pin_step")
        validate_step.add_section("Task", "Validate the PIN using the validate_pin tool.")
        validate_step.set_functions(["validate_pin"])
        validate_step.set_step_criteria("PIN has been validated successfully.")
        validate_step.set_valid_steps(["identify_intent", "verify_pin"])

        # ── Intent Identification ──────────────────────────────────

        intent_step = ctx.add_step("identify_intent")
        intent_step.add_section("Task",
            "Ask the customer how you can help them today and classify their intent."
        )
        intent_step.set_functions(["route_intent"])
        intent_step.set_step_criteria("Customer's intent has been identified.")
        intent_step.set_valid_steps([
            "check_balance", "offer_payment", "report_outage", "check_outage",
            "collect_start_details", "collect_stop_details", "collect_move_details",
            "check_usage", "check_service_status",
        ])

        # ── Balance Check ──────────────────────────────────────────

        balance_step = ctx.add_step("check_balance")
        balance_step.add_section("Task",
            "Get the customer's balance using get_balance and tell them the amount."
        )
        balance_step.set_functions(["get_balance"])
        balance_step.set_step_criteria("Balance has been shared with the customer.")
        balance_step.set_valid_steps(["offer_payment", "wrap_up", "identify_intent"])

        # ── Pay Bill Flow ─────────────────────────────────────────

        payment_step = ctx.add_step("offer_payment")
        payment_step.add_section("Task",
            "The customer wants to pay their bill. Use get_balance to check "
            "the amount if needed, then use process_payment to collect their "
            "credit card payment."
        )
        payment_step.set_functions(["get_balance", "process_payment"])
        payment_step.set_step_criteria("Payment has been processed or customer declined.")
        payment_step.set_valid_steps(["wrap_up", "identify_intent"])

        # ── Outage Flow ────────────────────────────────────────────

        report_step = ctx.add_step("report_outage")
        report_step.add_section("Task",
            "Report a power outage for the customer. Ask what's happening (complete outage, flickering, etc.) "
            "and file the report."
        )
        report_step.set_functions(["report_outage"])
        report_step.set_step_criteria("Outage report filed.")
        report_step.set_valid_steps(["wrap_up", "identify_intent"])

        check_outage_step = ctx.add_step("check_outage")
        check_outage_step.add_section("Task",
            "Check for active outages in the customer's area and share the details."
        )
        check_outage_step.set_functions(["check_outage_status"])
        check_outage_step.set_step_criteria("Outage status shared with customer.")
        check_outage_step.set_valid_steps(["report_outage", "wrap_up", "identify_intent"])

        # ── Service Start (gather → submit) ────────────────────────

        ctx.add_step("collect_start_details") \
            .set_text("Collect details for new service start.") \
            .set_functions("none") \
            .set_gather_info(
                output_key="start_answers",
                completion_action="next_step",
                prompt="Collect the details needed to start new electric service.",
            ) \
            .add_gather_question("address", "What is the address for the new service?") \
            .add_gather_question("city", "What city?") \
            .add_gather_question("state", "What state?", prompt="Accept state name or abbreviation. Submit as 2-letter abbreviation.") \
            .add_gather_question("zip_code", "And the ZIP code?") \
            .add_gather_question("requested_date", "When would you like service to start?",
                                 confirm=True, prompt="Accept natural language date. Submit in YYYY-MM-DD format.") \
            .set_valid_steps(["submit_start", "wrap_up", "identify_intent"])

        submit_start = ctx.add_step("submit_start")
        submit_start.add_section("Task", "Submit the service start request using request_start_service.")
        submit_start.set_functions(["request_start_service"])
        submit_start.set_step_criteria("Service start request submitted.")
        submit_start.set_valid_steps(["wrap_up", "identify_intent"])

        # ── Service Stop ───────────────────────────────────────────

        ctx.add_step("collect_stop_details") \
            .set_text("Collect details for service disconnection.") \
            .set_functions("none") \
            .set_gather_info(
                output_key="stop_answers",
                completion_action="next_step",
                prompt="Collect the requested disconnection date and any notes.",
            ) \
            .add_gather_question("requested_date", "When would you like service disconnected?",
                                 confirm=True, prompt="Accept natural language date. Submit in YYYY-MM-DD format.") \
            .add_gather_question("notes", "Is there a reason for the disconnection? This is optional.",
                                 prompt="Optional. Accept any text or 'none'.") \
            .set_valid_steps(["submit_stop", "wrap_up", "identify_intent"])

        submit_stop = ctx.add_step("submit_stop")
        submit_stop.add_section("Task", "Submit the service stop request using request_stop_service.")
        submit_stop.set_functions(["request_stop_service"])
        submit_stop.set_step_criteria("Service stop request submitted.")
        submit_stop.set_valid_steps(["wrap_up", "identify_intent"])

        # ── Service Move (gather → submit) ─────────────────────────

        ctx.add_step("collect_move_details") \
            .set_text("Collect details for service move.") \
            .set_functions("none") \
            .set_gather_info(
                output_key="move_answers",
                completion_action="next_step",
                prompt="Collect the new address and move date.",
            ) \
            .add_gather_question("new_address", "What is the new address?") \
            .add_gather_question("new_city", "What city?") \
            .add_gather_question("new_state", "What state?", prompt="Accept state name or abbreviation. Submit as 2-letter abbreviation.") \
            .add_gather_question("new_zip", "And the ZIP code?") \
            .add_gather_question("requested_date", "When would you like the move to happen?",
                                 confirm=True, prompt="Accept natural language date. Submit in YYYY-MM-DD format.") \
            .set_valid_steps(["submit_move", "wrap_up", "identify_intent"])

        submit_move = ctx.add_step("submit_move")
        submit_move.add_section("Task", "Submit the service move request using request_move_service.")
        submit_move.set_functions(["request_move_service"])
        submit_move.set_step_criteria("Service move request submitted.")
        submit_move.set_valid_steps(["wrap_up", "identify_intent"])

        # ── Usage & Service Status ─────────────────────────────────

        usage_step = ctx.add_step("check_usage")
        usage_step.add_section("Task", "Get recent usage data and share a summary with the customer.")
        usage_step.set_functions(["get_usage_history"])
        usage_step.set_step_criteria("Usage data shared.")
        usage_step.set_valid_steps(["wrap_up", "identify_intent"])

        status_step = ctx.add_step("check_service_status")
        status_step.add_section("Task", "Check pending service request status.")
        status_step.set_functions(["get_service_request_status"])
        status_step.set_step_criteria("Service request status shared.")
        status_step.set_valid_steps(["wrap_up", "identify_intent"])

        # ── Wrap Up ────────────────────────────────────────────────

        wrap_step = ctx.add_step("wrap_up")
        wrap_step.add_section("Task",
            "Ask if there's anything else you can help with. If not, use log_call to record "
            "the interaction, then say goodbye."
        )
        wrap_step.set_functions(["log_call", "restart"])
        wrap_step.set_step_criteria("Call has been logged and customer said goodbye.")
        wrap_step.set_valid_steps(["identify_intent"])

    # ── Per-Call Dynamic Config ────────────────────────────────────

    def _per_call_config(self, query_params, body_params, headers, agent):
        """Customize greeting and flow based on caller phone number."""
        call_data = (body_params or {}).get("call", {})
        caller_phone = call_data.get("caller_id_number", "")

        customer = None
        if caller_phone:
            result = mock_utility.lookup_customer_by_phone(caller_phone)
            if result["success"]:
                customer = result["customer"]

        ctx = agent._contexts_builder.get_context("default")
        greeting_step = ctx.get_step("greeting")
        greeting_step.clear_sections()

        if customer:
            # RETURNING CUSTOMER — skip account lookup, go straight to PIN
            profile = {
                "customer_id": customer["customer_id"],
                "first_name": customer["first_name"],
                "last_name": customer["last_name"],
                "account_number": customer["account_number"],
                "zone": customer["zone"],
                "service_status": customer["service_status"],
                "account_status": customer["account_status"],
                "phone": customer["phone"],
            }
            agent.update_global_data({
                "customer_profile": profile,
                "is_new_caller": False,
                "pin_verified": False,
            })

            first = customer["first_name"]
            greeting_step.add_section("Task", "Greet the returning customer and verify identity.")
            greeting_step.add_bullets("Process", [
                f"Say: 'Hi {first}, thanks for calling {COMPANY_NAME}!'",
                "Ask for their 4-digit security PIN to verify identity.",
                "Proceed to verify_pin step.",
            ])
            greeting_step.set_functions("none")
            greeting_step.set_valid_steps(["verify_pin"])

            # Remove account collection steps for returning callers
            for step_name in ["collect_account", "lookup_account"]:
                ctx.remove_step(step_name)

            agent.prompt_add_section("Customer Profile", "${global_data.customer_profile}")

        else:
            # NEW CALLER — need account number first
            agent.update_global_data({
                "customer_profile": None,
                "is_new_caller": True,
                "pin_verified": False,
            })

            greeting_step.add_section("Task", "Welcome the new caller.")
            greeting_step.add_bullets("Process", [
                f"Say: 'Thank you for calling {COMPANY_NAME}! How can I help you today?'",
                "Say: 'I'll need to look up your account first. Could you provide your account number?'",
                "Account numbers start with VE followed by a dash and five digits.",
                "Proceed to collect_account step.",
            ])
            greeting_step.set_functions("none")
            greeting_step.set_valid_steps(["collect_account"])

    # ── SWAIG Tools ────────────────────────────────────────────────

    def _define_tools(self):

        @self.tool(
            name="route_intent",
            description="Classify the customer's intent based on what they want to do.",
            parameters={
                "type": "object",
                "properties": {
                    "intent": {
                        "type": "string",
                        "description": "The classified intent",
                        "enum": ["pay_bill", "report_outage", "check_outage",
                                 "start_service", "stop_service", "move_service",
                                 "check_balance", "check_usage", "check_service_status"],
                    }
                },
                "required": ["intent"],
            },
            fillers={
                "en-US": [
                    "Let me get you to the right department.",
                    "Sure, I can help with that.",
                    "Absolutely, let me pull that up.",
                ],
            },
        )
        def route_intent(args, raw_data):
            intent = args.get("intent", "unknown")
            call_id = _get_call_id(raw_data)
            state = state_store.load_call_state(call_id)
            state["intent"] = intent
            state_store.save_call_state(call_id, state)

            messages = {
                "pay_bill": "I can help you pay your bill. Let me pull up your balance.",
                "report_outage": "I'm sorry to hear that. Let me file an outage report for you.",
                "check_outage": "Let me check the current outage status for your area.",
                "start_service": "I can help you start new electric service. I'll need a few details.",
                "stop_service": "I can help you disconnect your service. I'll need the details.",
                "move_service": "I can help you move your service. I'll need your new address.",
                "check_balance": "Let me look up your current balance.",
                "check_usage": "Let me pull up your recent usage data.",
                "check_service_status": "Let me check on your service requests.",
            }

            step_map = {
                "pay_bill": "offer_payment",
                "report_outage": "report_outage",
                "check_outage": "check_outage",
                "start_service": "collect_start_details",
                "stop_service": "collect_stop_details",
                "move_service": "collect_move_details",
                "check_balance": "check_balance",
                "check_usage": "check_usage",
                "check_service_status": "check_service_status",
            }

            result = SwaigFunctionResult(messages.get(intent, f"I'll help you with {intent}."))
            target = step_map.get(intent)
            if target:
                result.swml_change_step(target)
            return result

        @self.tool(
            name="lookup_customer",
            description="Look up a customer by their account number (format VE-XXXXX).",
            parameters={
                "type": "object",
                "properties": {
                    "account_number": {
                        "type": "string",
                        "description": "The customer's account number, e.g. VE-10100",
                    }
                },
                "required": ["account_number"],
            },
            fillers={
                "en-US": [
                    "Let me search for that account number.",
                    "Looking that up in our system now.",
                    "One moment while I pull up your account.",
                ],
            },
        )
        def lookup_customer(args, raw_data):
            acct = args.get("account_number", "").upper().strip()
            # Also check gather answers
            if not acct:
                gd = _get_global_data(raw_data)
                answers = gd.get("account_answers", {})
                acct = answers.get("account_number", "").upper().strip()

            if not acct:
                return SwaigFunctionResult(
                    "I need the account number to look up the account. "
                    "The format is VE followed by a dash and five digits, like VE-10100."
                )

            lookup = mock_utility.lookup_customer_by_account(acct)
            if not lookup["success"]:
                return SwaigFunctionResult(
                    "I wasn't able to find an account with that number. "
                    "Could you double check and try again?"
                )

            c = lookup["customer"]
            call_id = _get_call_id(raw_data)
            state = state_store.load_call_state(call_id)
            state["customer_id"] = c["customer_id"]
            state["first_name"] = c["first_name"]
            state["last_name"] = c["last_name"]
            state["account_number"] = c["account_number"]
            state["zone"] = c["zone"]
            state_store.save_call_state(call_id, state)

            result = SwaigFunctionResult(
                f"I found the account for {c['first_name']} {c['last_name']}. "
                f"For security, I need to verify your identity. "
                f"Could you please provide your 4-digit security PIN?"
            )
            result.update_global_data({
                "customer_profile": {
                    "customer_id": c["customer_id"],
                    "first_name": c["first_name"],
                    "last_name": c["last_name"],
                    "account_number": c["account_number"],
                    "zone": c["zone"],
                    "service_status": c["service_status"],
                    "account_status": c["account_status"],
                    "phone": c["phone"],
                },
                "is_new_caller": False,
                "pin_verified": False,
            })

            bal = mock_utility.get_customer_balance(c["customer_id"])
            result.swml_user_event({
                "type": "customer_loaded",
                "customer": {
                    "name": f"{c['first_name']} {c['last_name']}",
                    "account_masked": f"****{str(c['account_number'])[-4:]}",
                    "balance": bal.get("total_due") if bal.get("success") else None,
                    "status": c.get("account_status", "active"),
                },
            })
            return result

        @self.tool(
            name="validate_pin",
            description="Verify the customer's 4-digit security PIN.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {
                        "type": "integer",
                        "description": "The customer ID to verify",
                    },
                    "pin": {
                        "type": "string",
                        "description": "The 4-digit PIN provided by the customer",
                    },
                },
                "required": ["customer_id", "pin"],
            },
            fillers={
                "en-US": [
                    "Let me verify that PIN against our records.",
                    "Checking your security PIN now.",
                    "One moment while I validate your identity.",
                ],
            },
        )
        def validate_pin(args, raw_data):
            gd = _get_global_data(raw_data)
            customer_id = args.get("customer_id")
            pin = str(args.get("pin", ""))

            # Try global_data
            if not customer_id:
                profile = gd.get("customer_profile") or {}
                customer_id = profile.get("customer_id")

            # Try call state
            if not customer_id:
                call_id = _get_call_id(raw_data)
                state = state_store.load_call_state(call_id)
                customer_id = state.get("customer_id")

            # Try gather answers
            if not pin or len(pin) != 4:
                pin_answers = gd.get("pin_answers", {})
                pin = str(pin_answers.get("pin", ""))

            if not customer_id:
                return SwaigFunctionResult(
                    "I need to look up your account first. Could you provide your account number?"
                )
            if not pin or len(pin) != 4:
                return SwaigFunctionResult(
                    "I need your 4-digit security PIN to verify your identity."
                )

            validation = mock_utility.validate_customer_pin(customer_id, pin)
            if not validation["success"]:
                return SwaigFunctionResult("I'm having trouble verifying your account.")

            call_id = _get_call_id(raw_data)
            state = state_store.load_call_state(call_id)

            if validation.get("verified"):
                state["verified"] = True
                state_store.save_call_state(call_id, state)
                name = state.get("first_name", "")
                if not name:
                    profile = gd.get("customer_profile") or {}
                    name = profile.get("first_name", "")

                result = SwaigFunctionResult(
                    f"Thank you{', ' + name if name else ''}! Your identity has been verified. "
                    f"How can I help you today?"
                )
                result.update_global_data({"pin_verified": True})
                result.swml_change_step("identify_intent")
                return result
            else:
                attempts = state.get("pin_attempts", 0) + 1
                state["pin_attempts"] = attempts
                state_store.save_call_state(call_id, state)
                if attempts >= 3:
                    return SwaigFunctionResult(
                        "I'm sorry, that PIN is incorrect and you've reached the maximum attempts. "
                        "I'll need to transfer you to a representative."
                    )
                result = SwaigFunctionResult(
                    f"That PIN doesn't match our records. You have {3 - attempts} "
                    f"{'attempt' if 3 - attempts == 1 else 'attempts'} remaining. Please try again."
                )
                result.swml_change_step("verify_pin")
                return result

        @self.tool(
            name="get_balance",
            description="Get the current account balance and unpaid bills for a customer.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                },
                "required": ["customer_id"],
            },
            fillers={
                "en-US": [
                    "Let me pull up your billing information.",
                    "Checking your account balance now.",
                    "One moment while I look at your recent bills.",
                ],
            },
        )
        def get_balance(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            if not customer_id:
                return SwaigFunctionResult("I need to verify your account first.")

            bal = mock_utility.get_customer_balance(customer_id)
            if not bal["success"]:
                return SwaigFunctionResult("I'm having trouble accessing your billing information.")

            total = bal["total_due"]
            status = bal["account_status"]
            bills = bal["unpaid_bills"]

            call_id = _get_call_id(raw_data)
            state = state_store.load_call_state(call_id)
            state["balance"] = total
            state["unpaid_bills"] = bills
            state_store.save_call_state(call_id, state)

            if total == 0:
                return SwaigFunctionResult(
                    "Great news! Your account is current with a zero balance. No outstanding bills."
                )

            msg = f"Your current balance is ${total:.2f}."
            if status == "past_due":
                msg += " Please note that your account is past due."
            if bills:
                msg += f" You have {len(bills)} unpaid {'bill' if len(bills) == 1 else 'bills'}."
                for b in bills:
                    msg += f" {b['billing_period']}: ${b['amount_due']:.2f} due {b['due_date']}."
            return SwaigFunctionResult(msg)

        @self.tool(
            name="process_payment",
            description="Process a bill payment for the customer's account.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                    "amount": {"type": "number", "description": "Payment amount in dollars"},
                    "bill_id": {"type": "integer", "description": "The bill ID to apply payment to"},
                },
                "required": ["customer_id", "amount"],
            },
            fillers={
                "en-US": [
                    "Processing your payment now.",
                    "One moment while I submit that payment.",
                    "Let me apply that payment to your account.",
                ],
            },
        )
        def process_payment(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            amount = args.get("amount")

            if not customer_id:
                return SwaigFunctionResult("I need to verify your account first.")

            call_id = _get_call_id(raw_data)
            state = state_store.load_call_state(call_id)

            if not amount or amount <= 0:
                amount = state.get("balance")
                if not amount:
                    return SwaigFunctionResult("How much would you like to pay?")

            bill_id = args.get("bill_id")
            if not bill_id:
                bills = state.get("unpaid_bills", [])
                if bills:
                    bill_id = bills[0].get("bill_id")

            payment = mock_utility.record_payment(customer_id, amount, "credit_card", bill_id=bill_id)
            bal = mock_utility.get_customer_balance(customer_id)
            new_balance = bal["total_due"] if bal.get("success") else 0

            state["balance"] = new_balance
            state_store.save_call_state(call_id, state)

            result = SwaigFunctionResult(
                f"Your payment of ${amount:.2f} has been processed. "
                f"Your new balance is ${new_balance:.2f}. Is there anything else I can help you with?"
            )
            result.swml_user_event({
                "type": "payment_processed",
                "amount": amount,
                "balance": new_balance,
            })
            return result

        @self.tool(
            name="report_outage",
            description="Report a power outage for the customer's address.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                    "description": {
                        "type": "string",
                        "description": "Description of the outage (e.g. 'complete power loss')",
                    },
                },
                "required": ["customer_id"],
            },
            fillers={
                "en-US": [
                    "Filing your outage report with our dispatch team.",
                    "Let me log this outage for your area.",
                    "I'm checking if there are any known outages near you.",
                ],
            },
        )
        def report_outage_tool(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            desc = args.get("description")

            if not customer_id:
                return SwaigFunctionResult("I need to verify your account first.")

            rpt = mock_utility.report_outage(customer_id, desc)
            if not rpt["success"]:
                return SwaigFunctionResult("I wasn't able to file the outage report. Please try again.")

            if rpt.get("existing_outage"):
                result = SwaigFunctionResult(
                    f"Thank you for reporting. We already have an active outage in your area ({rpt['zone']}): "
                    f"{rpt['outage_description']}. "
                    f"Estimated restoration: {rpt['estimated_restoration']}. "
                    f"Your report (#{rpt['report_id']}) has been linked. "
                    f"Is there anything else I can help with?"
                )
            else:
                result = SwaigFunctionResult(
                    f"Your outage report (#{rpt['report_id']}) has been filed for {rpt['zone']}. "
                    f"A crew will investigate. Is there anything else I can help with?"
                )
            result.swml_user_event({
                "type": "outage_reported",
                "ticket": rpt["report_id"],
            })
            return result

        @self.tool(
            name="check_outage_status",
            description="Check for active outages in the customer's zone.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                },
                "required": ["customer_id"],
            },
            fillers={
                "en-US": [
                    "Let me check the outage map for your area.",
                    "Pulling up the current service status for your zone.",
                    "Checking with our operations team on any active outages.",
                ],
            },
        )
        def check_outage_status_tool(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            if not customer_id:
                return SwaigFunctionResult("I need to verify your account to check outage status.")

            status = mock_utility.check_outage_status(customer_id=customer_id)
            if not status["success"]:
                return SwaigFunctionResult("I'm having trouble checking outage status.")

            outages = status["outages"]
            zone = status["zone"]

            if not outages:
                return SwaigFunctionResult(
                    f"Good news! There are no active or scheduled outages in your area ({zone}). "
                    f"If you're experiencing an issue, I can file an outage report."
                )

            msg = f"Here's the outage information for {zone}:"
            for o in outages:
                msg += f" {o['description']} — status: {o['status']}."
                if o.get("estimated_restoration"):
                    msg += f" Estimated restoration: {o['estimated_restoration']}."
                msg += f" Affected customers: {o['affected_customers']}."
            msg += " Is there anything else I can help with?"
            return SwaigFunctionResult(msg)

        @self.tool(
            name="request_start_service",
            description="Submit a request to start new electric service at an address.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                    "address": {"type": "string", "description": "Service address"},
                    "city": {"type": "string", "description": "City"},
                    "state": {"type": "string", "description": "State abbreviation"},
                    "zip_code": {"type": "string", "description": "ZIP code"},
                    "requested_date": {"type": "string", "description": "Start date (YYYY-MM-DD)"},
                },
                "required": ["customer_id", "address", "city", "state", "zip_code", "requested_date"],
            },
            fillers={
                "en-US": [
                    "Submitting your new service request now.",
                    "Let me get that service activation scheduled.",
                    "I'm setting up the work order for your new address.",
                ],
            },
        )
        def request_start_service_tool(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            if not customer_id:
                return SwaigFunctionResult("I need to verify your account first.")

            # Pull from gather answers if not in args
            gd = _get_global_data(raw_data)
            answers = gd.get("start_answers", {})
            address = args.get("address") or answers.get("address")
            city = args.get("city") or answers.get("city")
            st = args.get("state") or answers.get("state")
            zipcode = args.get("zip_code") or answers.get("zip_code")
            date = args.get("requested_date") or answers.get("requested_date")

            missing = []
            if not address: missing.append("address")
            if not city: missing.append("city")
            if not st: missing.append("state")
            if not zipcode: missing.append("ZIP code")
            if not date: missing.append("requested date")
            if missing:
                return SwaigFunctionResult(f"I still need: {', '.join(missing)}.")

            res = mock_utility.request_start_service(customer_id, address, city, st, zipcode, date)
            if not res["success"]:
                return SwaigFunctionResult("There was an issue submitting your request.")

            result = SwaigFunctionResult(
                f"Your service start request has been submitted (Request #{res['request_id']}). "
                f"Service is scheduled to begin at {address} on {res['requested_date']}. "
                f"Is there anything else I can help with?"
            )
            result.swml_user_event({
                "type": "service_request_created",
                "kind": "start",
                "id": res["request_id"],
            })
            return result

        @self.tool(
            name="request_stop_service",
            description="Submit a request to disconnect/stop electric service.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                    "requested_date": {"type": "string", "description": "Disconnection date (YYYY-MM-DD)"},
                    "notes": {"type": "string", "description": "Reason for disconnection"},
                },
                "required": ["customer_id", "requested_date"],
            },
            fillers={
                "en-US": [
                    "I'm scheduling your disconnection request.",
                    "Let me submit that service stop for you.",
                    "Processing the disconnection order now.",
                ],
            },
        )
        def request_stop_service_tool(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            if not customer_id:
                return SwaigFunctionResult("I need to verify your account first.")

            gd = _get_global_data(raw_data)
            answers = gd.get("stop_answers", {})
            date = args.get("requested_date") or answers.get("requested_date")
            notes = args.get("notes") or answers.get("notes")

            if not date:
                return SwaigFunctionResult("When would you like the service disconnected?")

            res = mock_utility.request_stop_service(customer_id, date, notes)
            if not res["success"]:
                return SwaigFunctionResult("There was an issue submitting your request.")

            result = SwaigFunctionResult(
                f"Your disconnection request has been submitted (Request #{res['request_id']}). "
                f"Service will be disconnected on {res['requested_date']}. "
                f"You'll receive a final bill. Is there anything else?"
            )
            result.swml_user_event({
                "type": "service_request_created",
                "kind": "stop",
                "id": res["request_id"],
            })
            return result

        @self.tool(
            name="request_move_service",
            description="Submit a request to move electric service to a new address.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                    "new_address": {"type": "string", "description": "New address"},
                    "new_city": {"type": "string", "description": "New city"},
                    "new_state": {"type": "string", "description": "New state"},
                    "new_zip": {"type": "string", "description": "New ZIP"},
                    "requested_date": {"type": "string", "description": "Move date (YYYY-MM-DD)"},
                },
                "required": ["customer_id", "new_address", "new_city", "new_state", "new_zip", "requested_date"],
            },
            fillers={
                "en-US": [
                    "I'm coordinating the service transfer to your new address.",
                    "Setting up the move order for you now.",
                    "Let me get that address change submitted.",
                ],
            },
        )
        def request_move_service_tool(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            if not customer_id:
                return SwaigFunctionResult("I need to verify your account first.")

            gd = _get_global_data(raw_data)
            answers = gd.get("move_answers", {})
            addr = args.get("new_address") or answers.get("new_address")
            city = args.get("new_city") or answers.get("new_city")
            st = args.get("new_state") or answers.get("new_state")
            zipcode = args.get("new_zip") or answers.get("new_zip")
            date = args.get("requested_date") or answers.get("requested_date")

            missing = []
            if not addr: missing.append("new address")
            if not city: missing.append("city")
            if not st: missing.append("state")
            if not zipcode: missing.append("ZIP code")
            if not date: missing.append("move date")
            if missing:
                return SwaigFunctionResult(f"I still need: {', '.join(missing)}.")

            res = mock_utility.request_move_service(customer_id, addr, city, st, zipcode, date)
            if not res["success"]:
                return SwaigFunctionResult("There was an issue submitting your request.")

            result = SwaigFunctionResult(
                f"Your move request has been submitted (Request #{res['request_id']}). "
                f"Service will transfer to {res['new_address']} on {res['requested_date']}. "
                f"Is there anything else?"
            )
            result.swml_user_event({
                "type": "service_request_created",
                "kind": "move",
                "id": res["request_id"],
            })
            return result

        @self.tool(
            name="get_usage_history",
            description="Get recent electricity usage data for a customer.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                },
                "required": ["customer_id"],
            },
            fillers={
                "en-US": [
                    "Let me pull up your meter readings.",
                    "Checking your recent electricity consumption.",
                    "I'm looking at your usage data for the past month.",
                ],
            },
        )
        def get_usage_history_tool(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            if not customer_id:
                return SwaigFunctionResult("I need to verify your account first.")

            usage = mock_utility.get_usage_history(customer_id)
            if not usage["success"]:
                return SwaigFunctionResult("I'm having trouble accessing your usage data.")

            msg = (
                f"Here's your usage summary for the last {usage['days_covered']} days: "
                f"Total usage: {usage['total_kwh']} kilowatt hours. "
                f"Average daily usage: {usage['average_daily_kwh']} kilowatt hours per day."
            )
            if usage.get("readings"):
                msg += " Recent daily readings:"
                for r in usage["readings"][:5]:
                    msg += f" {r['reading_date']}: {r['usage_kwh']} kWh."
            msg += " Is there anything else I can help with?"
            return SwaigFunctionResult(msg)

        @self.tool(
            name="get_service_request_status",
            description="Check the status of pending service requests for a customer.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "The customer ID"},
                },
                "required": ["customer_id"],
            },
            fillers={
                "en-US": [
                    "Let me check on your open service requests.",
                    "Looking up the status of your pending work orders.",
                    "I'm pulling up your service request history.",
                ],
            },
        )
        def get_service_request_status_tool(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data)
            if not customer_id:
                return SwaigFunctionResult("I need to verify your account first.")

            res = mock_utility.get_service_request_status(customer_id)
            if not res["success"]:
                return SwaigFunctionResult("I'm having trouble checking service requests.")

            reqs = res["requests"]
            if not reqs:
                return SwaigFunctionResult(
                    "You don't have any pending service requests. Is there anything else?"
                )

            msg = f"You have {len(reqs)} service {'request' if len(reqs) == 1 else 'requests'}:"
            for r in reqs:
                msg += f" {r['request_type'].title()} (#{r['request_id']}): {r['status']}."
                if r.get("requested_date"):
                    msg += f" Scheduled for {r['requested_date']}."
            msg += " Is there anything else?"
            return SwaigFunctionResult(msg)

        @self.tool(
            name="log_call",
            description="Log the call interaction before ending. Call this when wrapping up.",
            parameters={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "integer", "description": "Customer ID (0 if unidentified)"},
                    "intent": {
                        "type": "string",
                        "description": "Primary intent",
                        "enum": ["pay_bill", "report_outage", "check_outage",
                                 "start_service", "stop_service", "move_service",
                                 "check_balance", "check_usage", "check_service_status",
                                 "general_inquiry"],
                    },
                    "outcome": {
                        "type": "string",
                        "description": "Outcome of the call",
                        "enum": ["resolved", "transferred", "incomplete"],
                    },
                    "summary": {"type": "string", "description": "Brief summary"},
                },
                "required": ["customer_id", "intent", "outcome", "summary"],
            },
            fillers={
                "en-US": [
                    "Let me save a record of our conversation.",
                    "I'm wrapping up the notes on your call.",
                ],
            },
        )
        def log_call_tool(args, raw_data):
            customer_id = _resolve_customer_id(args, raw_data) or 0
            intent = args.get("intent", "unknown")
            outcome = args.get("outcome", "completed")
            summary = args.get("summary", "")
            call_id = _get_call_id(raw_data)

            gd = _get_global_data(raw_data)
            profile = gd.get("customer_profile") or {}
            name = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()

            mock_utility.log_call(customer_id, call_id, "inbound", intent, outcome, summary)
            state_store.save_call_log(call_id, customer_id=customer_id, customer_name=name,
                          phone=profile.get("phone"), call_type="inbound",
                          intent=intent, outcome=outcome, summary=summary)

            state_store.cleanup_stale_states()
            state_store.delete_call_state(call_id)

            return SwaigFunctionResult(
                f"Thank you for calling {COMPANY_NAME}! Have a great day. Goodbye!"
            )

        @self.tool(
            name="restart",
            description="Return to intent identification. Use when customer wants to do something else.",
            parameters={"type": "object", "properties": {}},
            fillers={
                "en-US": [
                    "Of course, let me bring that up.",
                    "Sure thing, happy to help with something else.",
                ],
            },
        )
        def restart_tool(args, raw_data):
            call_id = _get_call_id(raw_data)
            state = state_store.load_call_state(call_id)
            state["intent"] = None
            state_store.save_call_state(call_id, state)
            result = SwaigFunctionResult("Of course! What else can I help you with?")
            result.swml_change_step("identify_intent")
            return result


# ── Helper Functions ───────────────────────────────────────────────

def _get_call_id(raw_data):
    return (raw_data.get("call_id")
            or raw_data.get("meta_data", {}).get("call_id", "")
            or "unknown")


def _get_global_data(raw_data):
    return raw_data.get("global_data") or raw_data.get("meta_data", {}).get("global_data") or {}


def _resolve_customer_id(args, raw_data):
    cid = args.get("customer_id")
    if cid:
        return cid
    gd = _get_global_data(raw_data)
    profile = gd.get("customer_profile") or {}
    cid = profile.get("customer_id")
    if cid:
        return cid
    call_id = _get_call_id(raw_data)
    state = state_store.load_call_state(call_id)
    return state.get("customer_id")
