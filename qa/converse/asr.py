"""Seeded ASR-noise filter: what the caller said -> what the agent "heard".

Real callers reach the agent through speech recognition, which can turn
"Can you tell me about prompt and pray?" into "PrEP and PrEP" and lead an
agent to explain HIV medication. This filter replays plausible mishearings
deterministically (same seed + same text + same turn -> same output) so a
failing scenario reproduces.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass, field

# Phrase-level mishearings, most specific first. Each maps a phrase (matched
# case-insensitively on word boundaries) to candidate transcriptions.
PHRASE_MISHEARINGS: dict[str, list[str]] = {
    "prompt and pray": ["PrEP and PrEP", "prompt and prey", "prom and pray"],
    "signalwire": ["signal wire", "single wire", "signal fire"],
    "swaig": ["swag", "sway", "swig"],
    "swml": ["swim all", "S W M L", "swimmel"],
    "guacamole": ["walk a mole", "guac a molly"],
    "burrito": ["bureau", "burrito's"],
    "quesadilla": ["case a dia", "casa dia"],
    "pepperoni": ["pepper only", "pepperonis"],
    "reservation": ["reservations", "preservation"],
    "furnace": ["furnish", "for nice"],
    "blackjack": ["black jack", "black jacket"],
    "hit me": ["hit knee", "his me"],
    "pin": ["pen", "pinned"],
    "account number": ["count number", "account numbers"],
    "pickup": ["pick of", "pick up"],
    "watchlist": ["watch list", "wash list"],
}

# Word-level confusions applied at a lower rate.
WORD_MISHEARINGS: dict[str, list[str]] = {
    "two": ["to", "too"],
    "four": ["for"],
    "for": ["four"],
    "eight": ["ate"],
    "nine": ["mine"],
    "fifteen": ["fifty"],
    "fifty": ["fifteen"],
    "thirteen": ["thirty"],
    "cancel": ["council"],
    "yes": ["yeah", "yet"],
    "no": ["know"],
    "right": ["write"],
    "taco": ["talk o", "tacos"],
    "tacos": ["talk those"],
    "large": ["march"],
    "sauce": ["source"],
    "crust": ["crossed"],
}

# The "prompt and pray" mishearing, exposed for tests and scenarios.
INCIDENT_SAID = "prompt and pray"
INCIDENT_HEARD = "PrEP and PrEP"


@dataclass
class ASRNoise:
    """``rate``: chance each phrase match is misheard. ``word_rate``: chance
    each single confusable word is. ``force``: phrases always misheard, using
    their FIRST candidate (so ``prompt and pray`` -> ``PrEP and PrEP``)."""
    seed: int = 0
    rate: float = 0.0
    word_rate: float = 0.0
    force: list[str] = field(default_factory=list)
    extra: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def from_config(cls, cfg: dict | None, seed: int | None = None) -> "ASRNoise":
        cfg = dict(cfg or {})
        if seed is not None:
            cfg["seed"] = seed
        return cls(seed=int(cfg.get("seed", 0)), rate=float(cfg.get("rate", 0.0)),
                   word_rate=float(cfg.get("word_rate", 0.0)),
                   force=[str(p).lower() for p in cfg.get("force") or []],
                   extra={str(k).lower(): list(v) for k, v in
                          (cfg.get("mishearings") or {}).items()})

    @property
    def enabled(self) -> bool:
        return bool(self.rate or self.word_rate or self.force or self.extra)

    def _rng(self, text: str, turn: int) -> random.Random:
        # A string seed hashes deterministically (unlike hash()), so runs
        # reproduce across processes and PYTHONHASHSEED values.
        return random.Random(f"{self.seed}:{turn}:{text}")

    def perturb(self, text: str, turn: int = 0) -> str:
        if not text or not self.enabled:
            return text
        rng = self._rng(text, turn)
        table = {**PHRASE_MISHEARINGS, **self.extra}
        out = text
        for phrase in sorted(table, key=len, reverse=True):
            pattern = re.compile(r"\b" + re.escape(phrase) + r"\b", re.IGNORECASE)
            forced = phrase in self.force

            def repl(m, phrase=phrase, forced=forced):
                if forced:
                    return table[phrase][0]
                if self.rate and rng.random() < self.rate:
                    return rng.choice(table[phrase])
                return m.group(0)

            out = pattern.sub(repl, out)
        if self.word_rate:
            def wrepl(m):
                word = m.group(0)
                cands = WORD_MISHEARINGS.get(word.lower())
                if cands and rng.random() < self.word_rate:
                    return rng.choice(cands)
                return word
            out = re.sub(r"\b[A-Za-z']+\b", wrepl, out)
        return out
