"""What survives the move between chat and voice.

Ported from signalwire-demos/chat-order-status order_status/conversations.py.
Facts (order number, address, eta) belong to the whole thread, keyed by the
root id; each chat leg after the first gets a ".N" suffix because the AI Chat
API needs a fresh conversation id per leg. In-process memory, single worker,
like every other session structure in this app.
"""
from __future__ import annotations

import threading
import time

FACT_LABELS = {
    "order_number": "The customer's order number is {v}.",
    "address": "The delivery address on file is {v}.",
    "eta": "The delivery estimate already given is {v}.",
    "status": "The order status already given is {v}.",
}


class ConversationStore:
    def __init__(self):
        self._facts: dict[str, dict] = {}
        self._legs: dict[str, int] = {}          # root -> N of the current chat leg
        self._captured: dict[str, tuple[str, str | None]] = {}  # root -> (medium, summary)
        self._touched: dict[str, float] = {}
        self._lock = threading.Lock()

    @staticmethod
    def root_id(conv_id: str) -> str:
        return str(conv_id).split(".", 1)[0]

    def _touch(self, root: str) -> None:
        self._touched[root] = time.time()

    # ── chat leg ids ──────────────────────────────────────────────────
    def current_chat_id(self, root: str) -> str:
        with self._lock:
            n = self._legs.get(root, 0)
        return root if n == 0 else f"{root}.{n}"

    def next_chat_id(self, root: str) -> str:
        with self._lock:
            n = self._legs.get(root, 0) + 1
            self._legs[root] = n
            self._touch(root)
            return f"{root}.{n}"

    # ── facts ─────────────────────────────────────────────────────────
    def remember(self, conv_id: str, **facts) -> dict:
        root = self.root_id(conv_id)
        with self._lock:
            known = self._facts.setdefault(root, {})
            known.update({k: v for k, v in facts.items() if v is not None})
            self._touch(root)
            return dict(known)

    def known(self, conv_id: str) -> dict:
        root = self.root_id(conv_id)
        with self._lock:
            return dict(self._facts.get(root, {}))

    # ── legs ──────────────────────────────────────────────────────────
    def capture(self, conv_id: str, medium: str, summary: str | None) -> str:
        root = self.root_id(conv_id)
        with self._lock:
            self._captured[root] = (medium, (summary or "").strip() or None)
            self._touch(root)
        return root

    def last_medium(self, root: str) -> str | None:
        with self._lock:
            cap = self._captured.get(root)
        return cap[0] if cap else None

    def summary(self, root: str) -> str | None:
        with self._lock:
            cap = self._captured.get(root)
        return cap[1] if cap else None

    def context_text(self, root: str) -> str | None:
        with self._lock:
            facts = dict(self._facts.get(root, {}))
            cap = self._captured.get(root)
        if not facts and not cap:
            return None
        lines = [FACT_LABELS.get(k, "Known: {v}.").format(v=v) for k, v in facts.items()]
        if cap:
            medium, summary = cap
            lines.append(f"The customer was talking to you a moment ago by {medium} and chose to continue here.")
            if summary:
                lines.append(f"What happened there: {summary}")
        return " ".join(lines)

    # ── housekeeping ──────────────────────────────────────────────────
    def evict_idle(self, max_age_s: float = 900, now: float | None = None) -> None:
        now = time.time() if now is None else now
        cutoff = now - max_age_s
        with self._lock:
            for root, ts in list(self._touched.items()):
                if ts < cutoff:
                    for d in (self._facts, self._legs, self._captured, self._touched):
                        d.pop(root, None)
