"""Moving one chat conversation onto a voice call and back.

  To voice       The page asks /api/insurance/chat/escalate to end the
                 text leg, gets a guest token from .../call-token, and dials
                 the agent's Call Fabric address with the Browser SDK, passing
                 the chat handle and a random nonce in userVariables.
  Back to text   The page posts .../handoff with the nonce. HandoffRouter
                 ends the call, waits for its transcript (post-prompt), and
                 mints a handle for the next leg, <id>.1.

Every leg's visible transcript is recorded here, keyed by the conversation's
root id, and each new leg's prompt starts with what came before.

The SignalWire wire contract (routes, nonce, ordering) is HandoffRouter's; this
module supplies the policy callbacks it asks for.
"""
import asyncio
import threading
import time

from signalwire.ai_chat import AIChatClient, ConversationNotFoundError

# Ghost-call guard: the agent ends every voice leg at this limit server-side.
# "5m" fired after ~9s on the wire (2026-11-10); the seconds form is proven.
CALL_HARD_STOP = "300s"
MAX_HISTORY_CHARS = 6000
MAX_AGE_SECONDS = 3 * 3600   # a conversation untouched this long is forgotten
MAX_ROOTS = 2000             # hard cap on remembered conversations, oldest first


def root_of(conversation_id: str) -> str:
    """Legs share a root: chat-abc, chat-abc.1, chat-abc.2 ..."""
    return conversation_id.split(".", 1)[0]


class Legs:
    """In-process record of every leg of every conversation.

    Durable enough for one process, which is also HandoffRouter's nonce scope.
    Bounded: a conversation untouched for MAX_AGE_SECONDS is dropped, and at
    most MAX_ROOTS are kept (oldest first). Pruning is lazy, on add, bind and
    history.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.records: dict[str, list[dict]] = {}
        self.call_conv: dict[str, str] = {}             # call id -> conversation id
        self.recorded: dict[str, threading.Event] = {}  # conversation id -> voice leg recorded
        self._touched: dict[str, float] = {}            # root id -> last write

    def _touch(self, conversation_id: str) -> None:
        self._touched[root_of(conversation_id)] = time.time()

    def _prune(self) -> None:
        """Call with the lock held."""
        now = time.time()
        stale = {r for r, t in self._touched.items() if now - t > MAX_AGE_SECONDS}
        over = len(self._touched) - len(stale) - MAX_ROOTS
        if over > 0:
            live = sorted((t, r) for r, t in self._touched.items() if r not in stale)
            stale.update(r for _, r in live[:over])
        if not stale:
            return
        for r in stale:
            self._touched.pop(r, None)
            self.records.pop(r, None)
        self.call_conv = {c: v for c, v in self.call_conv.items() if root_of(v) not in stale}
        self.recorded = {c: e for c, e in self.recorded.items() if root_of(c) not in stale}

    def add(self, conversation_id: str, medium: str, messages: list[dict], summary: str = "") -> None:
        with self._lock:
            self._prune()
            self._touch(conversation_id)
            self.records.setdefault(root_of(conversation_id), []).append({
                "medium": medium,
                "conversation_id": conversation_id,
                "messages": messages,
                "summary": summary,
                "at": time.time(),
            })

    def history(self, conversation_id: str) -> list[dict]:
        with self._lock:
            self._prune()
            return list(self.records.get(root_of(conversation_id), []))

    def bind_call(self, call_id: str, conversation_id: str) -> None:
        with self._lock:
            self._prune()
            self._touch(conversation_id)
            self.call_conv.setdefault(call_id, conversation_id)
            self.recorded.setdefault(conversation_id, threading.Event())

    def record_call(self, call_id: str, call_log: list, summary: str) -> str | None:
        """Store a finished call's transcript. Returns its conversation id.

        Check, store and flag happen under one lock, so a duplicate post-prompt
        racing the first cannot store twice, and a waiter never wakes before
        the transcript is in `records`.
        """
        with self._lock:
            conversation_id = self.call_conv.get(call_id)
            if not conversation_id:
                return None
            event = self.recorded.setdefault(conversation_id, threading.Event())
            if not event.is_set():
                self.add(conversation_id, "voice", visible(call_log), summary)
                event.set()
            return conversation_id

    async def wait_recorded(self, conversation_id: str, timeout: float) -> bool:
        """Wait for the voice leg's transcript, at most `timeout` seconds.

        The wait runs in a worker thread (threading.Event), so it holds one
        thread from the default pool for up to `timeout`; callers pass 25s.
        """
        with self._lock:
            event = self.recorded.setdefault(conversation_id, threading.Event())
        return await asyncio.to_thread(event.wait, timeout)


def visible(messages: list | None) -> list[dict]:
    """Only what a person said or heard: user and assistant turns with text."""
    out = []
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
            content = m.get("content")
            if isinstance(content, str) and content.strip():
                out.append({"role": m["role"], "content": content.strip()})
    return out


def history_text(legs: list[dict]) -> str:
    """Render earlier legs for a prompt, newest kept when over the cap."""
    blocks = []
    for leg in legs:
        label = "Text chat" if leg["medium"] == "chat" else "Voice call"
        lines = [f"[{label}]"]
        for m in leg["messages"]:
            who = "Visitor" if m["role"] == "user" else "You"
            lines.append(f"{who}: {m['content']}")
        if leg["medium"] == "voice" and not leg["messages"]:
            lines.append("(The call ended before anything was said.)")
        blocks.append("\n".join(lines))
    text = "\n\n".join(blocks)
    return text if len(text) <= MAX_HISTORY_CHARS else "…" + text[-MAX_HISTORY_CHARS:]


# ── HandoffRouter policy callbacks ────────────────────────────────────


def make_capture_leg(client: AIChatClient, legs: Legs):
    async def capture_leg(conversation_id: str, medium: str) -> bool:
        if medium == "chat":
            # Snapshot the text leg, then end it. An ended conversation can't be
            # read back, so the order matters.
            try:
                log = await client.log(conversation_id)
                legs.add(conversation_id, "chat", visible(log.messages))
            except ConversationNotFoundError:
                return True  # already gone; nothing more to record
            await client.end(conversation_id)
            return True
        # Voice: the transcript arrives in the post-prompt webhook a few seconds
        # after the call ends. Wait for it, event-driven.
        return await legs.wait_recorded(conversation_id, timeout=25)

    return capture_leg


def make_end_call(rest_for):
    """`rest_for` is a zero-argument callable returning the REST client, so the
    client is only built when a call actually has to be ended."""
    async def end_call(call_id: str) -> None:
        try:
            await asyncio.to_thread(rest_for().calling.end, call_id)
        except Exception:
            pass  # already ended: the visitor or the hard stop got there first

    return end_call


def make_send_message(rest_for):
    async def send_message(call_id: str, text: str) -> bool:
        await asyncio.to_thread(rest_for().calling.ai_message, call_id, role="user", message_text=text)
        return True

    return send_message
