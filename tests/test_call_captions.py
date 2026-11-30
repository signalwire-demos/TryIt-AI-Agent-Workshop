"""Live captions for the workshop's browser call widget.

The widget renders captions from the Live Wire feed, which is UNAUTHENTICATED
(routes/workshop_api.py:live_events_stream). That endpoint deliberately never
passes the raw debug payload through -- it emits server-built fields only. So
caption text arrives as its own server-built field rather than by widening the
projection to include `data`, and it carries conversation turns only: an event
with no speaker role and no utterance text yields no caption at all.
"""
from workshop.live_events import LiveEventBus, caption_from_event


# -- caption_from_event: extraction ----------------------------------------

def test_caption_reads_assistant_turn_from_platform_envelope():
    # The verified platform shape: {"call_info": {...}, "<event_name>": {...}}.
    cap = caption_from_event("ai_response", {
        "call_info": {"call_id": "c1"},
        "ai_response": {"role": "assistant", "content": "Hi, I'm Sigmond."},
    })
    assert cap == {"role": "assistant", "text": "Hi, I'm Sigmond."}


def test_caption_reads_caller_turn():
    cap = caption_from_event("caller_speech", {
        "call_info": {},
        "caller_speech": {"role": "user", "text": "Tell me a joke."},
    })
    assert cap == {"role": "user", "text": "Tell me a joke."}


def test_caption_reads_a_flat_payload_without_an_envelope():
    cap = caption_from_event("ai_response", {"role": "assistant", "content": "Sure."})
    assert cap == {"role": "assistant", "text": "Sure."}


def test_caption_reads_utterance_as_a_nested_dict():
    # derive_event_type() classifies any payload carrying `utterance` as
    # speech_detected; the utterance itself may be a dict rather than a string.
    cap = caption_from_event("speech_detected", {
        "speech_detected": {"utterance": {"role": "user", "text": "Chicago"}},
    })
    assert cap == {"role": "user", "text": "Chicago"}


def test_caption_infers_the_caller_role_from_a_bare_utterance():
    # An utterance with no role is the caller speaking -- that is the only
    # side the platform's speech detector reports on.
    cap = caption_from_event("speech_detected", {"utterance": "what's the weather"})
    assert cap == {"role": "user", "text": "what's the weather"}


def test_caption_is_not_truncated_at_the_summary_cap():
    # _summarize() clips content to 60 chars, which is unreadable as a
    # caption. The caption field carries the full turn.
    long = "You can absolutely do that, and here is the long-winded reason why it works the way it does."
    assert len(long) > 60
    cap = caption_from_event("ai_response", {"role": "assistant", "content": long})
    assert cap["text"] == long


# -- caption_from_event: what must NOT become a caption ---------------------

def test_no_caption_for_a_tool_result():
    # Tool traffic belongs in the console, not in the conversation captions.
    assert caption_from_event("function:tell_joke", {
        "function:tell_joke": {"result": "Why did the chicken..."},
    }) is None


def test_no_caption_for_a_step_change():
    assert caption_from_event("step_change", {"step_name": "greeting"}) is None


def test_no_caption_for_a_latency_report():
    assert caption_from_event("latency_report", {"latency": 812}) is None


def test_no_caption_for_a_system_prompt():
    # The system prompt is not spoken and must never be shown to the caller.
    assert caption_from_event("system_prompt", {
        "role": "system", "content": "You are Sigmond, a cheerful assistant.",
    }) is None


def test_no_caption_for_empty_or_whitespace_text():
    assert caption_from_event("ai_response", {"role": "assistant", "content": ""}) is None
    assert caption_from_event("ai_response", {"role": "assistant", "content": "   "}) is None


def test_no_caption_for_a_non_dict_payload():
    assert caption_from_event("ai_response", None) is None
    assert caption_from_event("ai_response", "just a string") is None


# -- the bus stores the caption alongside the summary ----------------------

def test_bus_stamps_a_caption_onto_a_conversation_event():
    bus = LiveEventBus()
    bus.emit("ai", "ai_response",
             {"role": "assistant", "content": "Hello there."}, session_id="s1")
    evs, _ = bus.drain(0, session_id="s1")
    assert evs[0]["caption"] == {"role": "assistant", "text": "Hello there."}


def test_bus_stamps_none_for_a_non_conversation_event():
    bus = LiveEventBus()
    bus.emit("swaig", "function:tell_joke", {"result": "ha"}, session_id="s1")
    evs, _ = bus.drain(0, session_id="s1")
    # Present as a key (the public projection reads it unconditionally) but empty.
    assert evs[0]["caption"] is None


def test_bus_caption_survives_an_unserializable_payload():
    # emit() nulls `data` it cannot JSON-encode; caption must not blow up.
    bus = LiveEventBus()
    bus.emit("ai", "ai_response", {"role": "assistant", "content": object()},
             session_id="s1")
    evs, _ = bus.drain(0, session_id="s1")
    assert evs[0]["caption"] is None


# -- the public projection carries it, and nothing more -------------------

def test_public_event_exposes_caption_but_never_the_raw_payload():
    from routes.workshop_api import _public_live_event

    bus = LiveEventBus()
    bus.emit("ai", "ai_response", {
        "call_info": {"global_data": {"secret": "do-not-leak"}},
        "ai_response": {"role": "assistant", "content": "Hi."},
    }, session_id="s1")
    evs, _ = bus.drain(0, session_id="s1")

    pub = _public_live_event(evs[0])
    assert pub["caption"] == {"role": "assistant", "text": "Hi."}
    assert "data" not in pub
    assert "session_id" not in pub
    assert "do-not-leak" not in repr(pub)
