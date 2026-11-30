"""What the /staging workshop page shows for each hybrid version.

The same shape as STEPS_META in templates/workshop.html, built here so the
code panel shows each version's real source file: the current workshop
pastes its code into the template, and the paste can drift from what runs.
"""
from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent

_STEPS = [
    {
        "route": "/staging-hello",
        "file": "v1_hello.py",
        "step": "Version 1",
        "name": "Sigmond comes online",
        "short": "Hello",
        "tagline": "The simplest agent: a class, a prompt and a voice.",
        "callPrompt": "say hello to Sigmond and ask what he can help with.",
        "power": "The prompt sets personality, not rules.",
        "callouts": [
            (1, "class HybridHelloAgent", "AgentBase", "Every agent is a Python class. Subclass AgentBase and SignalWire serves it as a voice and chat agent."),
            (2, "add_language(", "The voice", "add_language() picks the voice callers hear and the filler words Sigmond says while he thinks."),
            (3, '"Style"', "Prompt = personality", "The prompt sets tone and style. Rules and facts belong in code, which is what version 2 adds."),
        ],
        "sigmond": "I'm Sigmond. Right now I'm a prompt and a voice, nothing more.",
        "desc": "A class, a prompt and a voice. Sigmond can chat, and that is all he can do so far.",
        "whatsNew": "The prompt sets personality, not rules.",
        "capabilities": ["Chat", "Voice"],
        "newCapabilities": ["Chat", "Voice"],
        "concepts": ["AgentBase", "add_language()", "prompt_add_section()"],
        "docs": [("AgentBase architecture", "/server-sdks/guides/agent-base"),
                 ("Prompts (POM)", "/server-sdks/guides/prompts-pom")],
        "helpPeek": "What does AgentBase give me without extra code?",
        "prompts": ["How are you today?", "What can you help me with?", "Tell me about yourself"],
    },
    {
        "route": "/staging-tools",
        "file": "v2_tools.py",
        "step": "Version 2",
        "name": "Sigmond gets tools",
        "short": "Tools",
        "tagline": "Facts live in code, so the answer is the same every time.",
        "callPrompt": "ask Sigmond for the weather in Chicago, then who built SignalWire.",
        "power": "Facts live in code: the model picks when to ask, your handler answers word for word.",
        "callouts": [
            (1, "register_weather_tool(", "A live tool", "Real weather from your server. The model pulls the city from what the caller said and calls it."),
            (2, "FACTS = {", "Facts in code", "Facts live in a Python dict, never in the prompt, so the model cannot reword or invent them."),
            (3, "def lookup_signalwire_fact", "Your handler answers word for word",
             "The model chooses when to call it. Your code chooses what it says."),
        ],
        "sigmond": "Now I ask your server. The weather and the facts come from code, not from my memory.",
        "desc": "Two kinds of tool: live weather, and a short list of facts that your code returns word for word.",
        "whatsNew": "Facts live in code: the model picks when to ask, your handler answers word for word.",
        "capabilities": ["Chat", "Voice", "Tool"],
        "newCapabilities": ["Tool"],
        "concepts": ["define_tool()", "FunctionResult", "Facts in code"],
        "docs": [("Defining functions", "/server-sdks/guides/defining-functions"),
                 ("Result actions", "/server-sdks/guides/result-actions")],
        "helpPeek": "Why do facts live in code instead of the prompt?",
        "prompts": ["What's the weather in Chicago?", "Who built SignalWire?",
                    "How do SignalWire agents work?"],
    },
    {
        "route": "/staging-knowledge",
        "file": "v3_knowledge.py",
        "step": "Version 3",
        "name": "Sigmond reads the docs",
        "short": "Knowledge",
        "tagline": "One line plugs in a knowledge base.",
        "callPrompt": "ask Sigmond what tool calling is, then what time it is in Tokyo.",
        "power": "Knowledge plugs in with one line: the same search Sigmond uses. DataSphere is the hosted version.",
        "callouts": [
            (1, 'add_skill("datetime")', "Skills", "One line each. Built-in skills like datetime and math add ready-made tools without writing a handler."),
            (2, '"native_vector_search"', "Sigmond's knowledge, one line",
             "The same search server Sigmond uses, added as a skill."),
            (3, "knowledge.search_skill_params(settings)", "Same knowledge, voice or chat",
             "The skill's format callback shapes each answer for the channel it came in on."),
        ],
        "sigmond": "Now I can look things up. One skill line gives me the SignalWire docs.",
        "desc": "Built-in skills for time and math, and one line that adds a search over SignalWire's knowledge.",
        "whatsNew": "Knowledge plugs in with one line: the same search Sigmond uses. DataSphere is the hosted version.",
        "capabilities": ["Chat", "Voice", "Tool", "Knowledge"],
        "newCapabilities": ["Knowledge"],
        "concepts": ["add_skill()", "native_vector_search", "DataSphere"],
        "docs": [("Understanding skills", "/server-sdks/guides/understanding-skills"),
                 ("DataSphere", "/server-sdks/reference/python/agents/skills/datasphere")],
        "helpPeek": "How does one line add SignalWire's docs?",
        "prompts": ["What time is it in Tokyo?", "What is tool calling?",
                    "How do I transfer a call to a person?"],
    },
    {
        "route": "/staging-complete",
        "file": "v4_complete.py",
        "step": "Version 4",
        "name": "Code runs the conversation",
        "short": "Complete",
        "tagline": "Steps decide which tools exist at each moment.",
        "callPrompt": "ask Sigmond something, then ask to talk to someone at SignalWire.",
        "power": "Code runs the conversation, not the prompt.",
        "callouts": [
            (1, "define_contexts(", "A state machine in code",
             "Steps decide which tools exist at each moment."),
            (2, 'swml_change_step("take_question")', "Code moves the call",
             "A tool moves the call to the next step, not the model."),
            (3, "def save_handoff", "Code checks, then saves",
             "The contact is validated in Python before anything is stored."),
        ],
        "sigmond": "If you want a person, code moves me into a hand-off step and checks what I save.",
        "desc": "Everything from version 3, plus a state machine that hands the caller to the SignalWire team and checks the details before saving.",
        "whatsNew": "Code runs the conversation, not the prompt.",
        "capabilities": ["Chat", "Voice", "Tool", "Knowledge", "Hand-off"],
        "newCapabilities": ["Hand-off"],
        "concepts": ["define_contexts()", "swml_change_step()", "gather_info"],
        "docs": [("Contexts and steps", "/server-sdks/guides/contexts-workflows"),
                 ("Info gatherer", "/server-sdks/guides/info-gatherer")],
        "helpPeek": "How does code decide when to hand off to a person?",
        "prompts": ["What's the weather in Austin?", "Can I talk to someone at SignalWire?",
                    "What is 15% of 80?"],
    },
]


OFFLINE_PROMPT = "This version is offline right now. Try another version, or ask for help."


def staging_steps(unavailable=()) -> list[dict]:
    out = []
    for s in _STEPS:
        code = (HERE / s["file"]).read_text(encoding="utf-8")
        out.append({
            "route": s["route"], "step": s["step"], "name": s["name"], "short": s["short"],
            "callPrompt": (OFFLINE_PROMPT if s["route"].lstrip("/") in unavailable
                           else s["callPrompt"]), "tagline": s["tagline"],
            "codeSpotlight": {
                "lang": s["file"], "power": s["power"], "fullCode": code,
                "callouts": [{"id": i, "anchor": a, "title": t, "body": b}
                             for i, a, t, b in s["callouts"]],
                "sigmond": s["sigmond"],
            },
            "stem": s["file"][:-3], "desc": s["desc"], "whatsNew": s["whatsNew"],
            "capabilities": s["capabilities"], "newCapabilities": s["newCapabilities"],
            "concepts": s["concepts"], "requiredKeys": [],
            "docs": [{"label": l, "url": u} for l, u in s["docs"]],
            "prompts": s["prompts"], "helpPeek": s["helpPeek"],
        })
    return out
