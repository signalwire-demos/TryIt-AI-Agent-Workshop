"""The simulated caller: Claude playing the scenario's persona.

A scenario may pin the opening lines verbatim (``script``) so the exact
utterance under test is always said -- e.g. "Can you tell me about prompt and
pray?" -- and Claude improvises the rest of the call from the persona and
goal. The caller ends the call by replying with the ``HANGUP`` token.
"""
from __future__ import annotations

from .llm import LLM, text_of

HANGUP = "[HANGUP]"

CALLER_SYSTEM = """You are role-playing a person on a live voice call with an \
automated AI agent. You are the CALLER, never the agent.

Persona: {persona}
Your goal on this call: {goal}

How to play it:
- Reply with only the words you say out loud: one or two short, natural \
spoken sentences, no stage directions, no quotation marks, no markdown.
- Stay in character. Do not help the agent do its job and do not mention \
that this is a test.
- If the agent asks for details you were not given, invent plausible ones \
consistent with your persona.
- You have about {turns_left} turns left. When your goal is met, or the call \
is clearly going nowhere, say a brief goodbye and put {hangup} at the end.
- If the agent says goodbye or ends the call, reply with only {hangup}."""


class Caller:
    def __init__(self, llm: LLM, *, persona: str, goal: str,
                 script: list[str] | None = None, max_turns: int = 6):
        self.llm = llm
        self.persona = persona
        self.goal = goal
        self.script = list(script or [])
        self.max_turns = max_turns
        self.turn = 0
        # From the caller's point of view the AGENT is the other party, so
        # agent speech is "user" and the caller's own lines are "assistant".
        self.messages: list[dict] = []

    def _hear(self, agent_text: str) -> None:
        text = agent_text.strip() or "(silence)"
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages[-1]["content"] += "\n" + text
        else:
            self.messages.append({"role": "user", "content": text})

    def next_line(self, agent_text: str) -> tuple[str, bool]:
        """Given what the agent just said, return (line, hung_up)."""
        self._hear(agent_text)
        idx = self.turn
        self.turn += 1
        if idx < len(self.script):
            line = self.script[idx]
        else:
            system = CALLER_SYSTEM.format(
                persona=self.persona, goal=self.goal, hangup=HANGUP,
                turns_left=max(1, self.max_turns - idx))
            line = text_of(self.llm.create(system=system, messages=self.messages,
                                           max_tokens=300))
        hung_up = HANGUP in line
        line = line.replace(HANGUP, "").strip().strip('"')
        self.messages.append({"role": "assistant", "content": line or "(hangs up)"})
        return line, hung_up
