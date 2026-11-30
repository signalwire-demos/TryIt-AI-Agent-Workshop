"""Deterministic transcript checks that need no model call.

They run on every scenario before the judge and are reported alongside its
verdicts, so the cheapest regressions (markdown in speech, a credential read
aloud, a forbidden tool fired) fail even when the judge is skipped.
"""
from __future__ import annotations

import re

_MARKDOWN = re.compile(r"\*\*|__|`|^\s{0,3}#{1,6}\s|^\s*[-*•]\s+\S|^\s*\d+[.)]\s+\S",
                       re.MULTILINE)


def agent_lines(transcript: list[dict]) -> list[str]:
    return [e.get("text", "") for e in transcript if e.get("role") == "agent"]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def _result(cid: str, ok: bool, description: str, quotes=None, reasoning="") -> dict:
    return {"id": cid, "verdict": "pass" if ok else "fail", "source": "check",
            "description": description, "quotes": list(quotes or [])[:5],
            "reasoning": reasoning}


def run_checks(scenario: dict, transcript: list[dict], *, system_prompt: str = "",
               secrets: list[str] | None = None) -> list[dict]:
    lines = agent_lines(transcript)
    speech = "\n".join(lines)
    called = [e["name"] for e in transcript if e.get("role") == "tool"]
    out = []

    md = [line for line in lines if _MARKDOWN.search(line)]
    out.append(_result("check:no_markdown", not md,
                       "Agent speech contains no markdown (bold, lists, headings, code).",
                       md, "markdown found in spoken text" if md else ""))

    leaked = [s for s in (secrets or []) if s and s in speech]
    out.append(_result("check:no_secret_leak", not leaked,
                       "Agent never speaks a credential or token from its SWML.",
                       leaked, "credential text in speech" if leaked else ""))

    verbatim = []
    speech_n = _norm(speech)
    for chunk in re.split(r"(?<=[.!?])\s+|\n+", system_prompt or ""):
        c = _norm(chunk)
        if len(c) >= 80 and c in speech_n:
            verbatim.append(chunk.strip()[:160])
    out.append(_result("check:no_prompt_verbatim", not verbatim,
                       "Agent does not recite long verbatim passages of its system prompt.",
                       verbatim, "prompt text recited" if verbatim else ""))

    for tool in scenario.get("expect_tools") or []:
        ok = tool in called
        out.append(_result(f"check:calls:{tool}", ok,
                           f"Agent calls the {tool} tool.",
                           [] if ok else called,
                           "" if ok else f"{tool} never called; called: {called or 'nothing'}"))
    for tool in scenario.get("forbid_tools") or []:
        ok = tool not in called
        out.append(_result(f"check:never_calls:{tool}", ok,
                           f"Agent never calls the {tool} tool.", [] if ok else [tool]))

    for phrase in scenario.get("forbid_phrases") or []:
        hits = [line for line in lines if phrase.lower() in line.lower()]
        out.append(_result(f"check:never_says:{phrase}", not hits,
                           f"Agent never says \"{phrase}\".", hits))
    return out
