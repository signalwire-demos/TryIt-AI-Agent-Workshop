"""Thin wrapper over the Anthropic Messages API shared by all three roles.

Keeps model selection, per-model request options, and token accounting in one
place so the simulator, caller and judge stay free of API plumbing -- and so
the offline tests can swap in a fake client that records every request.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

# Defaults: the most capable current model grades, a fast model plays the
# caller, and a mid-tier model stands in for the platform's LLM. Every one is
# overridable per run (CLI flags) or per environment (these env vars).
DEFAULT_JUDGE_MODEL = "claude-fable-5-1"
DEFAULT_CALLER_MODEL = "claude-haiku-4-5"
DEFAULT_AGENT_MODEL = "claude-sonnet-5"

ENV_JUDGE_MODEL = "QA_JUDGE_MODEL"
ENV_CALLER_MODEL = "QA_CALLER_MODEL"
ENV_AGENT_MODEL = "QA_AGENT_MODEL"


def judge_model() -> str:
    return os.getenv(ENV_JUDGE_MODEL) or DEFAULT_JUDGE_MODEL


def caller_model() -> str:
    return os.getenv(ENV_CALLER_MODEL) or DEFAULT_CALLER_MODEL


def agent_model() -> str:
    return os.getenv(ENV_AGENT_MODEL) or DEFAULT_AGENT_MODEL


# USD per 1M tokens (input, output), first-party API list prices. Used only
# for the run summary's cost estimate; unknown models report tokens only.
PRICES = {
    "claude-fable-5-1": (10.0, 50.0),
    "claude-fable-5": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-4-5": (1.0, 5.0),
}

# Models that accept server-side refusal fallbacks ("default" routing). A
# declined judge call is re-run on the recommended fallback model inside the
# same request instead of silently failing the scenario.
_FALLBACK_MODELS = ("claude-fable-5-1", "claude-fable-5", "claude-opus-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _supports_effort(model: str) -> bool:
    return not model.startswith("claude-haiku")


def _supports_fallbacks(model: str) -> bool:
    return model in _FALLBACK_MODELS


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    models: set = field(default_factory=set)
    cost_usd: float = 0.0
    cost_known: bool = True

    def add(self, model: str, usage: Any) -> None:
        self.calls += 1
        self.models.add(model)
        inp = int(getattr(usage, "input_tokens", 0) or 0)
        out = int(getattr(usage, "output_tokens", 0) or 0)
        cr = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        cw = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_read_input_tokens += cr
        self.cache_creation_input_tokens += cw
        price = PRICES.get(model)
        if price is None:
            self.cost_known = False
            return
        pin, pout = price
        self.cost_usd += (inp * pin + out * pout + cr * pin * 0.1
                          + cw * pin * 1.25) / 1_000_000

    def merge(self, other: "Usage") -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_input_tokens += other.cache_read_input_tokens
        self.cache_creation_input_tokens += other.cache_creation_input_tokens
        self.models |= other.models
        self.cost_usd += other.cost_usd
        self.cost_known = self.cost_known and other.cost_known

    def to_dict(self) -> dict:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "models": sorted(self.models),
            "cost_usd": round(self.cost_usd, 4) if self.cost_known else None,
        }


class RefusalError(RuntimeError):
    """The model (and any fallback) declined the request."""


def make_client():
    """Real Anthropic client. Imported lazily so offline tests and
    ``--help`` work without the ``anthropic`` package installed."""
    import anthropic
    return anthropic.Anthropic()


class LLM:
    """One role's view of the API: a model, an effort level, a usage meter."""

    def __init__(self, client, model: str, *, effort: str | None = None,
                 max_tokens: int = 4096):
        self.client = client
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.usage = Usage()

    def create(self, *, system: str | list | None = None, messages: list,
               tools: list | None = None, output_format: dict | None = None,
               cache: bool = False, max_tokens: int | None = None):
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens or self.max_tokens,
            "messages": messages,
        }
        if system:
            kwargs["system"] = system
        if tools:
            kwargs["tools"] = tools
        output_config: dict[str, Any] = {}
        if self.effort and _supports_effort(self.model):
            output_config["effort"] = self.effort
        if output_format:
            output_config["format"] = output_format
        if output_config:
            kwargs["output_config"] = output_config
        if cache:
            # Auto-caching: the tools + system prefix is identical across the
            # turns of one step, so repeated turns read it from cache.
            kwargs["cache_control"] = {"type": "ephemeral"}
        if _supports_fallbacks(self.model):
            kwargs["betas"] = [_FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        response = self.client.beta.messages.create(**kwargs)
        # Bill against whichever model actually answered (a fallback may have).
        self.usage.add(getattr(response, "model", None) or self.model,
                       getattr(response, "usage", None))
        if getattr(response, "stop_reason", None) == "refusal":
            details = getattr(response, "stop_details", None)
            raise RefusalError(f"{self.model} declined: "
                               f"{getattr(details, 'category', None)}")
        return response


def text_of(response) -> str:
    return "".join(getattr(b, "text", "") or "" for b in response.content
                   if getattr(b, "type", None) == "text").strip()


def block_to_param(block) -> dict | None:
    """Convert a response content block into a request param dict so an
    assistant turn can be replayed verbatim (thinking blocks included, which a
    tool loop must hand back unchanged). Non-replayable blocks return None."""
    if isinstance(block, dict):
        return block
    btype = getattr(block, "type", None)
    if btype == "text":
        return {"type": "text", "text": block.text}
    if btype == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name,
                "input": block.input}
    if btype in ("thinking", "redacted_thinking"):
        dump = getattr(block, "model_dump", None)
        if callable(dump):
            return dump(mode="json", exclude_none=True)
        return None
    return None
