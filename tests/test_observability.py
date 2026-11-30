from routes.api import _derive_observability


def test_derive_from_call_log():
    payload = {
        "call_log": [
            {"role": "system", "content": "You are..."},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello there"},
            {"role": "assistant", "content": None,
             "tool_calls": [{"function": {"name": "highlight_pillar"}}]},
        ],
        "call_info": {"call_id": "abc"},
    }
    obs = _derive_observability(payload, duration_seconds=42)
    assert obs["duration_seconds"] == 42
    # system turns AND content-less tool-call turns are excluded from the
    # visible timeline (no empty transcript bubbles), but tool calls are still
    # counted independently of whether their turn has text.
    assert obs["turn_count"] == 2
    assert [t["role"] for t in obs["turns"]] == ["user", "assistant"]
    assert obs["swaig_count"] == 1
    assert obs["swaig_calls"][0]["name"] == "highlight_pillar"
    assert obs["recording_url"] is None


def test_derive_handles_empty_payload():
    obs = _derive_observability({}, duration_seconds=None)
    assert obs["turn_count"] == 0
    assert obs["swaig_count"] == 0
    assert obs["recording_url"] is None


def test_derive_finds_recording_url():
    payload = {"call_log": [], "call_info": {"record_call_url": "https://x/r.wav"}}
    obs = _derive_observability(payload, duration_seconds=1)
    assert obs["recording_url"] == "https://x/r.wav"
