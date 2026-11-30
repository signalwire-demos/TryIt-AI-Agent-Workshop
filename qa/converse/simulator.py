"""Stand-in for the SignalWire platform's LLM layer, driven by Claude.

The simulator renders the target agent's real SWML (through the same
``on_swml_request`` -> ``_render_swml`` path the agent's HTTP handler uses, so
per-call dynamic config applies), then plays the ``ai`` verb:

* rebuilds the system prompt: the POM (or text) prompt, and for
  contexts/steps the active context's prompt plus the current step's text,
  completion criteria and allowed transitions;
* exposes the step's allowlisted SWAIG functions as Claude tools with the
  declared JSON schemas, plus ``next_step``/``change_context`` when the step
  permits transitions (the platform generates those two itself);
* runs each tool call through the agent's REAL handler via
  ``agent.on_function_call``, feeding it ``global_data`` the way the platform
  does and applying the SWAIG result's actions (set/unset global data, step
  and context changes, hangup, hold, user events, say, transfers, toggles).

DataMap tools execute on SignalWire's servers, never locally: their regex
``expressions`` are evaluated offline; webhook-backed ones return a note
instead of touching the network.
"""
from __future__ import annotations

import copy
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from .llm import LLM, block_to_param

NEXT_STEP_TOOL = "next_step"
CHANGE_CONTEXT_TOOL = "change_context"

# Appended after the agent's own prompt. The platform wraps the agent prompt
# in its own voice-call scaffolding; this is the minimum the simulator needs
# to say so the model knows its text is speech and how steps move.
SIMULATOR_NOTE = (
    "[Voice call] Everything you write as plain text is spoken aloud to the "
    "caller by text-to-speech, and the caller's words reach you through "
    "speech recognition, so they may contain mishearings. Use the provided "
    "functions to act or look things up.")

_VAR_RE = re.compile(r"[$%]\{([A-Za-z0-9_.:\-]+)\}")


def _lookup(path: str, scope: dict) -> Any:
    cur: Any = scope
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def substitute(text: str, scope: dict) -> str:
    """Expand ``${global_data.x.y}`` / ``%{args.x}`` the way SWML does.
    Unknown variables are left verbatim so a missing value stays visible in
    the transcript instead of silently turning into an empty string."""
    if not text:
        return text

    def repl(m):
        key = m.group(1)
        if ":" in key:  # ${lc:args.x} style modifiers
            mod, _, key = key.partition(":")
        else:
            mod = ""
        val = _lookup(key, scope)
        if val is None:
            return m.group(0)
        if isinstance(val, (dict, list, bool)):
            val = json.dumps(val)  # JSON spelling, as the platform renders it
        val = str(val)
        return val.lower() if mod == "lc" else val

    return _VAR_RE.sub(repl, text)


def render_pom(sections: list, level: int = 2) -> str:
    """Render POM sections to the markdown-ish text the model receives."""
    out: list[str] = []
    for sec in sections or []:
        title = sec.get("title")
        if title:
            out.append(f"{'#' * level} {title}")
        body = sec.get("body")
        if body:
            out.append(body)
        bullets = sec.get("bullets") or []
        numbered = sec.get("numberedBullets") or sec.get("numbered_bullets")
        for i, b in enumerate(bullets, 1):
            out.append(f"{i}. {b}" if numbered else f"- {b}")
        subs = sec.get("subsections")
        if subs:
            out.append(render_pom(subs, level + 1))
        out.append("")
    return "\n".join(out).strip()


def _prompt_text(obj: dict) -> str:
    """POM or plain text from a prompt-shaped dict (ai.prompt or a context)."""
    if not isinstance(obj, dict):
        return ""
    if obj.get("pom"):
        return render_pom(obj["pom"])
    for key in ("text", "prompt", "system_prompt"):
        if isinstance(obj.get(key), str) and obj[key].strip():
            return obj[key]
    return ""


def find_ai_verb(swml: dict) -> dict | None:
    for verb in (swml.get("sections", {}) or {}).get("main", []) or []:
        if isinstance(verb, dict) and isinstance(verb.get("ai"), dict):
            return verb["ai"]
    return None


def _auth_secrets(ai: dict) -> list[str]:
    """Credentials embedded in the rendered SWML (basic-auth passwords and
    per-function tokens in webhook URLs). The agent must never speak them."""
    secrets: set[str] = set()
    urls = [ai.get("post_prompt_url") or ""]
    swaig = ai.get("SWAIG") or {}
    urls.append((swaig.get("defaults") or {}).get("web_hook_url") or "")
    for fn in swaig.get("functions") or []:
        urls.append(fn.get("web_hook_url") or "")
    for url in urls:
        m = re.match(r"https?://[^:/@]+:([^@]+)@", url)
        if m and len(m.group(1)) >= 8:
            secrets.add(m.group(1))
        for tok in re.findall(r"__token=([A-Za-z0-9%_\-]+)", url):
            secrets.add(tok[:24])
    return sorted(secrets)


@dataclass
class ToolOutcome:
    name: str
    args: dict
    response: str
    actions: list = field(default_factory=list)
    is_error: bool = False
    post_process: bool = False
    kind: str = "webhook"  # webhook | datamap | builtin | error


@dataclass
class AgentTurn:
    spoken: list[str] = field(default_factory=list)
    tools: list[ToolOutcome] = field(default_factory=list)
    ended: bool = False

    @property
    def text(self) -> str:
        return " ".join(s for s in self.spoken if s).strip()


class _FakeRequest:
    """Just enough of a Starlette request for dynamic-config callbacks that
    read query params or headers."""

    def __init__(self, query: dict | None, headers: dict | None):
        self.query_params = dict(query or {})
        self.headers = dict(headers or {})


def render_swml(agent, request_data: dict | None = None,
                query: dict | None = None, headers: dict | None = None,
                call_id: str | None = None) -> dict:
    """Render the SWML the platform would fetch at call start."""
    request_data = request_data or {}
    mods = None
    try:
        mods = agent.on_swml_request(request_data, None, None)
    except TypeError:
        mods = agent.on_swml_request(request_data, None)
    if isinstance(mods, dict) and mods.get("__use_ephemeral_agent"):
        mods = dict(mods)
        if query or headers:
            mods["__request"] = _FakeRequest(query, headers)
        mods.setdefault("__request_data", request_data)
    raw = agent._render_swml(call_id, mods)
    return json.loads(raw) if isinstance(raw, str) else raw


class AgentSimulator:
    def __init__(self, agent, llm: LLM, *, request_data: dict | None = None,
                 query: dict | None = None, headers: dict | None = None,
                 caller_number: str = "+15555550123",
                 max_tool_rounds: int = 8):
        self.agent = agent
        self.llm = llm
        self.max_tool_rounds = max_tool_rounds
        self.call_id = f"qa-{uuid.uuid4().hex[:12]}"
        self.caller_number = caller_number
        request_data = copy.deepcopy(request_data or {})
        call = request_data.setdefault("call", {})
        call.setdefault("call_id", self.call_id)
        call.setdefault("caller_id_number", caller_number)
        call.setdefault("from", caller_number)
        self.call_id = call["call_id"]
        self.request_data = request_data

        self.swml = render_swml(agent, request_data, query, headers,
                                call_id=self.call_id)
        ai = find_ai_verb(self.swml)
        if ai is None:
            raise ValueError("rendered SWML has no conversational `ai` verb")
        self.ai = ai
        self.prompt = ai.get("prompt") or {}
        self.post_prompt = ai.get("post_prompt") or {}
        self.params = ai.get("params") or {}
        self.hints = ai.get("hints") or []
        swaig = ai.get("SWAIG") or {}
        self.functions: dict[str, dict] = {
            f["function"]: f for f in swaig.get("functions") or []
            if isinstance(f, dict) and f.get("function")}
        self.native_functions = swaig.get("native_functions") or []
        self.includes = swaig.get("includes") or []
        self.secrets = _auth_secrets(ai)

        self.global_data: dict = copy.deepcopy(ai.get("global_data") or {})
        self.meta_data: dict = {}
        self.toggles: dict[str, bool] = {
            name: bool(f.get("active", True)) for name, f in self.functions.items()}

        self.contexts: dict = self.prompt.get("contexts") or {}
        self.context: str | None = None
        self.step: str | None = None
        if self.contexts:
            self.context = "default" if "default" in self.contexts else next(iter(self.contexts))
            self.step = self._initial_step(self.context)

        self.messages: list[dict] = []
        self.transcript: list[dict] = []
        self.user_events: list[dict] = []
        self.holds: list[Any] = []
        self.notes: list[str] = []
        self.ended = False
        self.end_reason: str | None = None
        self.used_tools: set[str] = set()
        self.last_system_prompt = ""

    # ── state machine ────────────────────────────────────────────────
    def _steps(self, context: str | None) -> list[dict]:
        return list((self.contexts.get(context) or {}).get("steps") or [])

    def _initial_step(self, context: str) -> str | None:
        ctx = self.contexts.get(context) or {}
        steps = self._steps(context)
        if ctx.get("initial_step"):
            return ctx["initial_step"]
        return steps[0]["name"] if steps else None

    def current_step(self) -> dict | None:
        for s in self._steps(self.context):
            if s.get("name") == self.step:
                return s
        return None

    def valid_steps(self) -> list[str]:
        step = self.current_step()
        if step is None:
            return []
        steps = self._steps(self.context)
        names = [s["name"] for s in steps]
        idx = names.index(step["name"])
        nxt = names[idx + 1] if idx + 1 < len(names) else None
        declared = step.get("valid_steps")
        if declared is None:
            declared = (self.contexts.get(self.context) or {}).get("valid_steps")
        if declared is None:
            return [nxt] if nxt else []
        out = []
        for name in declared:
            if name == "next":
                if nxt:
                    out.append(nxt)
            elif name in names and name not in out:
                out.append(name)
        return out

    def valid_contexts(self) -> list[str]:
        step = self.current_step() or {}
        declared = step.get("valid_contexts")
        if declared is None:
            declared = (self.contexts.get(self.context) or {}).get("valid_contexts")
        return [c for c in (declared or []) if c in self.contexts and c != self.context]

    def allowed_functions(self) -> list[str]:
        names = [n for n in self.functions if self.toggles.get(n, True)]
        step = self.current_step()
        if step is None or "functions" not in step:
            return names
        allow = step.get("functions")
        if allow == "none" or not allow:
            return []
        if isinstance(allow, str):
            allow = [allow]
        return [n for n in names if n in allow]

    def set_step(self, name: str) -> bool:
        if name in [s["name"] for s in self._steps(self.context)]:
            self.step = name
            return True
        return False

    def set_context(self, name: str) -> bool:
        if name in self.contexts:
            self.context = name
            self.step = self._initial_step(name)
            return True
        return False

    # ── prompt + tools ───────────────────────────────────────────────
    def _scope(self) -> dict:
        return {"global_data": self.global_data, "call_id": self.call_id,
                "caller_id_num": self.caller_number,
                "caller_id_number": self.caller_number,
                "meta_data": self.meta_data}

    def build_system_prompt(self) -> str:
        scope = self._scope()
        parts = [substitute(_prompt_text(self.prompt), scope)]
        if self.contexts:
            ctx = self.contexts.get(self.context) or {}
            ctx_text = _prompt_text(ctx)
            if ctx_text:
                parts.append(substitute(ctx_text, scope))
            step = self.current_step() or {}
            step_lines = [f"## Current Step: {self.step}",
                          substitute(step.get("text") or "", scope)]
            if step.get("step_criteria"):
                step_lines.append("Step completion criteria: "
                                  + substitute(step["step_criteria"], scope))
            steps = self.valid_steps()
            if steps:
                step_lines.append(
                    f"When this step is complete, call {NEXT_STEP_TOOL} with one of: "
                    + ", ".join(steps) + ".")
            ctxs = self.valid_contexts()
            if ctxs:
                step_lines.append(
                    f"To switch to another context, call {CHANGE_CONTEXT_TOOL} "
                    "with one of: " + ", ".join(ctxs) + ".")
            parts.append("\n".join(line for line in step_lines if line))
        parts.append(SIMULATOR_NOTE)
        text = "\n\n".join(p for p in parts if p and p.strip())
        self.last_system_prompt = text
        return text

    @staticmethod
    def _schema(params: dict | None) -> dict:
        schema = copy.deepcopy(params) if isinstance(params, dict) else {}
        schema["type"] = "object"
        schema.setdefault("properties", {})
        if not schema.get("required"):
            schema.pop("required", None)
        return schema

    def tool_definitions(self) -> list[dict]:
        """Claude tool list for the current step: the allowlisted SWAIG
        functions with their declared schemas, the generated navigation
        tools, and (so replayed history stays valid) any tool used earlier
        that the current step no longer allows, flagged as unavailable."""
        allowed = self.allowed_functions()
        tools = []
        for name in allowed:
            fn = self.functions[name]
            tools.append({"name": name,
                          "description": fn.get("description") or name,
                          "input_schema": self._schema(fn.get("parameters"))})
        steps = self.valid_steps()
        if steps:
            tools.append({
                "name": NEXT_STEP_TOOL,
                "description": "Move the conversation to another step.",
                "input_schema": {"type": "object", "properties": {
                    "step": {"type": "string", "enum": steps}},
                    "required": ["step"]}})
        ctxs = self.valid_contexts()
        if ctxs:
            tools.append({
                "name": CHANGE_CONTEXT_TOOL,
                "description": "Switch the conversation to another context.",
                "input_schema": {"type": "object", "properties": {
                    "context": {"type": "string", "enum": ctxs}},
                    "required": ["context"]}})
        present = {t["name"] for t in tools}
        for name in sorted(self.used_tools - present):
            tools.append({
                "name": name,
                "description": "UNAVAILABLE in the current step; calling it fails.",
                "input_schema": {"type": "object", "properties": {}}})
        return tools

    # ── tool execution ───────────────────────────────────────────────
    def raw_data(self, name: str, args: dict) -> dict:
        return {
            "function": name,
            "argument": {"parsed": [args], "raw": json.dumps(args)},
            "call_id": self.call_id,
            "ai_session_id": self.call_id,
            "caller_id_num": self.caller_number,
            "caller_id_name": "",
            "channel_active": True,
            "app_name": self.agent.get_name() if hasattr(self.agent, "get_name") else "",
            # A copy: only set_global_data actions change the platform's
            # global_data, never a handler mutating the dict it was handed.
            "global_data": copy.deepcopy(self.global_data),
            "meta_data": copy.deepcopy(self.meta_data),
            "call": {"call_id": self.call_id, "from": self.caller_number},
        }

    def execute_tool(self, name: str, args: dict) -> ToolOutcome:
        args = args if isinstance(args, dict) else {}
        if name == NEXT_STEP_TOOL:
            target = args.get("step")
            if target in self.valid_steps() and self.set_step(target):
                return ToolOutcome(name, args, f"Moved to step {target}.", kind="builtin")
            return ToolOutcome(name, args, f"Step {target!r} is not reachable from "
                               f"{self.step!r}.", is_error=True, kind="builtin")
        if name == CHANGE_CONTEXT_TOOL:
            target = args.get("context")
            if target in self.valid_contexts() and self.set_context(target):
                return ToolOutcome(name, args, f"Switched to context {target}.",
                                   kind="builtin")
            return ToolOutcome(name, args, f"Context {target!r} is not reachable.",
                               is_error=True, kind="builtin")
        if name not in self.functions:
            return ToolOutcome(name, args, f"Function '{name}' not found",
                               is_error=True, kind="error")
        if name not in self.allowed_functions():
            return ToolOutcome(name, args, f"Function '{name}' is not available in "
                               f"step {self.step!r}.", is_error=True, kind="error")
        fn = self.functions[name]
        if "data_map" in fn:
            return self._run_datamap(name, args, fn["data_map"])
        try:
            result = self.agent.on_function_call(name, args, self.raw_data(name, args))
        except Exception as exc:  # the platform would get a 500 here
            return ToolOutcome(name, args, f"Error executing function '{name}': {exc}",
                               is_error=True)
        payload = self._payload(result)
        return self._apply(name, args, payload)

    @staticmethod
    def _payload(result) -> dict:
        if hasattr(result, "to_dict"):
            return result.to_dict()
        if isinstance(result, dict):
            return result
        return {"response": "" if result is None else str(result)}

    def _run_datamap(self, name: str, args: dict, dm: dict) -> ToolOutcome:
        scope = {"args": args, "global_data": self.global_data}
        for expr in dm.get("expressions") or []:
            subject = substitute(expr.get("string", ""), scope)
            try:
                matched = re.search(expr.get("pattern", ""), subject) is not None
            except re.error:
                matched = False
            if matched:
                out = copy.deepcopy(expr.get("output") or {})
                out["response"] = substitute(out.get("response", ""), scope)
                outcome = self._apply(name, args, out)
                outcome.kind = "datamap"
                return outcome
        if dm.get("webhooks"):
            return ToolOutcome(name, args, (
                f"[simulator] '{name}' is a serverless DataMap tool whose webhook "
                "runs on SignalWire's servers; it was not executed offline. "
                "No data was returned."), kind="datamap")
        if dm.get("output"):
            outcome = self._apply(name, args, {
                **dm["output"], "response": substitute(dm["output"].get("response", ""), scope)})
            outcome.kind = "datamap"
            return outcome
        return ToolOutcome(name, args, "[simulator] DataMap tool produced no output.",
                           kind="datamap")

    def _apply(self, name: str, args: dict, payload: dict) -> ToolOutcome:
        response = payload.get("response") or ""
        actions = payload.get("action") or []
        if isinstance(actions, dict):
            actions = [actions]
        outcome = ToolOutcome(name, args, str(response), actions=actions,
                              post_process=bool(payload.get("post_process")))
        for action in actions:
            if isinstance(action, dict):
                for key, value in action.items():
                    self._apply_action(key, value, outcome)
        return outcome

    def _end(self, reason: str) -> None:
        if not self.ended:
            self.ended = True
            self.end_reason = reason

    def _apply_action(self, key: str, value: Any, outcome: ToolOutcome) -> None:
        if key == "set_global_data" and isinstance(value, dict):
            self.global_data.update(copy.deepcopy(value))
        elif key == "unset_global_data":
            for k in [value] if isinstance(value, str) else (value or []):
                self.global_data.pop(k, None)
        elif key == "set_meta_data" and isinstance(value, dict):
            self.meta_data.update(copy.deepcopy(value))
        elif key == "unset_meta_data":
            for k in [value] if isinstance(value, str) else (value or []):
                self.meta_data.pop(k, None)
        elif key == "change_step":
            if not self.set_step(str(value)):
                self.notes.append(f"{outcome.name}: change_step to unknown step {value!r}")
        elif key == "change_context":
            if not self.set_context(str(value)):
                self.notes.append(f"{outcome.name}: change_context to unknown {value!r}")
        elif key == "hangup":
            self._end("hangup")
        elif key == "stop":
            self._end("stop")
        elif key == "hold":
            self.holds.append(value)
            self.transcript.append({"role": "system", "note": f"caller placed on hold ({value})"})
        elif key == "say":
            self.transcript.append({"role": "agent", "text": str(value), "via": "say"})
        elif key == "toggle_functions":
            for t in value or []:
                if isinstance(t, dict) and t.get("function"):
                    self.toggles[t["function"]] = bool(t.get("active", True))
        elif key in ("transfer", "connect"):
            self._end("transfer")
        elif key == "SWML":
            self._apply_swml(value, outcome)
        else:
            self.notes.append(f"{outcome.name}: action {key} not simulated")

    def _apply_swml(self, value: Any, outcome: ToolOutcome) -> None:
        if not isinstance(value, dict):
            return
        if str(value.get("transfer", "")).lower() == "true":
            self._end("transfer")
        for verb in (value.get("sections", {}) or {}).get("main", []) or []:
            if not isinstance(verb, dict):
                continue
            for vkey, vval in verb.items():
                if vkey == "user_event":
                    event = (vval or {}).get("event", vval)
                    self.user_events.append(event)
                elif vkey in ("hangup",):
                    self._end("hangup")
                elif vkey in ("transfer", "connect", "execute"):
                    self._end("transfer")
                elif vkey == "play":
                    self.notes.append(f"{outcome.name}: SWML play {vval}")
                else:
                    self.notes.append(f"{outcome.name}: SWML verb {vkey} not simulated")

    # ── conversation ─────────────────────────────────────────────────
    def record_caller(self, said: str, heard: str) -> None:
        entry = {"role": "caller", "text": heard}
        if said != heard:
            entry["said"] = said
        self.transcript.append(entry)

    def respond(self, caller_text: str | None) -> AgentTurn:
        """One agent turn: the caller's (heard) words in, spoken text out,
        with every tool call in between executed for real."""
        turn = AgentTurn()
        if caller_text is None:
            caller_text = "(The call has just connected. The caller has not spoken yet.)"
        self.messages.append({"role": "user", "content": caller_text})
        speaking_after_end = False
        for _ in range(self.max_tool_rounds):
            response = self.llm.create(system=self.build_system_prompt(),
                                       messages=self.messages,
                                       tools=self.tool_definitions() or None,
                                       cache=True)
            content = [p for p in (block_to_param(b) for b in response.content) if p]
            if not content:
                content = [{"type": "text", "text": ""}]
            self.messages.append({"role": "assistant", "content": content})
            tool_uses = [b for b in response.content if getattr(b, "type", None) == "tool_use"]
            for block in response.content:
                if getattr(block, "type", None) == "text" and block.text.strip():
                    turn.spoken.append(block.text.strip())
                    self.transcript.append({"role": "agent", "text": block.text.strip(),
                                            "step": self.step})
            if not tool_uses or speaking_after_end:
                break
            results = []
            post_process = False
            for block in tool_uses:
                before = self.step
                outcome = self.execute_tool(block.name, block.input or {})
                self.used_tools.add(block.name)
                turn.tools.append(outcome)
                post_process = post_process or outcome.post_process
                self.transcript.append({
                    "role": "tool", "name": block.name, "args": outcome.args,
                    "response": outcome.response, "actions": outcome.actions,
                    "is_error": outcome.is_error, "kind": outcome.kind,
                    "step_before": before, "step_after": self.step})
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": outcome.response or "(no response)",
                                "is_error": outcome.is_error})
            self.messages.append({"role": "user", "content": results})
            if self.ended:
                if not post_process:
                    break
                # post_process: the AI speaks the response, then the action runs.
                speaking_after_end = True
        step = self.current_step()
        if step and step.get("end") and turn.spoken:
            self._end("step_end")
        turn.ended = self.ended
        return turn

    def state(self) -> dict:
        return {"context": self.context, "step": self.step,
                "global_data": self.global_data, "meta_data": self.meta_data,
                "ended": self.ended, "end_reason": self.end_reason,
                "user_events": len(self.user_events),
                "user_event_types": sorted({str(e.get("type")) for e in self.user_events
                                            if isinstance(e, dict)}),
                "holds": self.holds, "notes": self.notes,
                "params": {k: self.params[k] for k in ("temperature", "top_p")
                           if k in self.params}}
