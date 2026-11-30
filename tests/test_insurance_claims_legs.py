"""Unit tests for the claim intake's leg store and transcript helpers."""
import asyncio

from experiences.insurance_claims import legs as voice


def test_root_and_history_span_legs():
    legs = voice.Legs()
    legs.add("chat-abc", "chat", [{"role": "user", "content": "hi"}])
    legs.add("chat-abc.1", "voice", [{"role": "assistant", "content": "hello by phone"}])
    assert voice.root_of("chat-abc.2") == "chat-abc"
    text = voice.history_text(legs.history("chat-abc.2"))
    assert "[Text chat]" in text and "Visitor: hi" in text
    assert "[Voice call]" in text and "You: hello by phone" in text


def test_visible_drops_prompt_and_tools():
    log = [
        {"role": "system", "content": "You are Riley"},
        {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "record_claim_detail"}}]},
        {"role": "tool", "content": "Recorded"},
        {"role": "user", "content": "  yes it is  "},
        {"role": "assistant", "content": "Thanks."},
    ]
    assert voice.visible(log) == [{"role": "user", "content": "yes it is"},
                                  {"role": "assistant", "content": "Thanks."}]


def test_history_text_keeps_the_newest_when_over_the_cap():
    big = [{"role": "user", "content": "x" * 5000}, {"role": "assistant", "content": "NEWEST"}]
    legs = [{"medium": "chat", "messages": big}, {"medium": "chat", "messages": big}]
    text = voice.history_text(legs)
    assert len(text) <= voice.MAX_HISTORY_CHARS + 1 and text.endswith("NEWEST")


def test_empty_voice_leg_says_so():
    text = voice.history_text([{"medium": "voice", "messages": []}])
    assert "ended before anything was said" in text


def test_record_call_unblocks_waiter_once():
    legs = voice.Legs()
    legs.bind_call("call-1", "chat-abc")

    async def run():
        waiter = asyncio.create_task(legs.wait_recorded("chat-abc", timeout=5))
        await asyncio.sleep(0.05)
        assert legs.record_call("call-1", [{"role": "user", "content": "yes"}], "s") == "chat-abc"
        assert legs.record_call("call-1", [{"role": "user", "content": "dup"}], "s") == "chat-abc"
        return await waiter

    assert asyncio.run(run()) is True
    assert len(legs.history("chat-abc")) == 1  # the duplicate post-prompt is ignored


def test_unknown_call_is_not_recorded():
    assert voice.Legs().record_call("stranger", [], "") is None


def test_hard_stop_is_in_seconds():
    # "5m" fired about 9s into a call on the wire (2026-11-10).
    assert voice.CALL_HARD_STOP == "300s"
