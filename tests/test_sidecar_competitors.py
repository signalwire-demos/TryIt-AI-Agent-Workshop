import types

from experiences.sidecar.competitors import (AlertSink, CompetitorDetector,
                                             alert_frame, call_state,
                                             default_competitors,
                                             position_frame, tokenize)


def test_tokenize_normalizes_possessive():
    assert tokenize("Acme's cloud, Northwind!") == ["acme", "cloud", "northwind"]


def test_fires_once_per_mention_as_early_as_possible():
    d = CompetitorDetector(["Northwind", "Acme"])
    out = d.feed(leg="rep", text="we looked at Northwind last", ts=1.0, utterance_id="u1")
    assert [m.name for m in out] == ["Northwind"]
    assert out[0].matched == "Northwind" and out[0].token_index == 3
    assert d.feed(leg="rep", text="year", ts=1.1, utterance_id="u1") == []


def test_holds_one_token_on_ambiguous_prefix_then_picks_longest():
    d = CompetitorDetector(["Acme", "Acme Cloud"])
    assert d.feed(leg="rep", text="we run Acme", ts=1.0, utterance_id="u1") == []
    out = d.feed(leg="rep", text="Cloud for the desk", ts=1.2, utterance_id="u1")
    assert [m.name for m in out] == ["Acme Cloud"]


def test_final_flushes_held_prefix():
    d = CompetitorDetector(["Acme", "Acme Cloud"])
    assert d.feed(leg="rep", text="we run Acme", ts=1.0, utterance_id="u1") == []
    out = d.feed(leg="rep", text="", ts=1.1, utterance_id="u1", is_final=True)
    assert [m.name for m in out] == ["Acme"]


def test_words_after_counts_tokens_following_the_match():
    d = CompetitorDetector(["Acme Cloud"])
    out = d.feed(leg="rep", text="running Acme Cloud for most of the support desk", ts=1.0,
                 utterance_id="u1")
    assert d.words_after("rep", "u1", out[0]) == 6
    d.feed(leg="rep", text="so I want to know", ts=1.2, utterance_id="u1", is_final=True)
    # buffer is gone after final; count must have been read before or cached
    assert d.words_after("rep", "u1", out[0]) == 11


def test_sink_dedupes_and_merges_sources():
    s = AlertSink(dedupe_seconds=8.0)
    a, new = s.record(name="Acme", matched="Acme", leg="rep", at=10.0, source="local")
    assert new and a.sources == ["local"]
    b, new2 = s.record(name="Acme", matched="acme", leg="rep", at=13.0, source="swaig")
    assert not new2 and b is a and a.sources == ["local", "swaig"]
    c, new3 = s.record(name="Acme", matched="Acme", leg="rep", at=30.0, source="local")
    assert new3 and c is not a
    assert a.as_dict()["sources"] == ["local", "swaig"]


def test_default_competitors_env_overrides(monkeypatch):
    monkeypatch.setenv("SIDECAR_COMPETITORS", "Acme Cloud, Northwind")
    assert default_competitors() == ["Acme Cloud", "Northwind"]
    monkeypatch.delenv("SIDECAR_COMPETITORS")
    assert len(default_competitors()) >= 1


def test_alert_frame_and_position_frame_shapes():
    s = AlertSink(dedupe_seconds=8.0)
    alert, _ = s.record(name="Acme", matched="Acme", leg="rep", at=10.0, source="local")

    frame = alert_frame("call-1", alert, words_to_come=6)
    assert frame == {
        "type": "competitor_alert",
        "call_id": "call-1",
        "name": "Acme",
        "matched": "Acme",
        "leg": "rep",
        "at": 10.0,
        "sources": ["local"],
        "words_to_come": 6,
    }

    pos = position_frame("call-1", alert, words_to_come=6)
    assert pos == {
        "type": "competitor_alert_position",
        "call_id": "call-1",
        "name": "Acme",
        "at": 10.0,
        "words_to_come": 6,
    }


def test_call_state_bound_keeps_the_requested_call():
    """call_state caps app.state.sidecar_detectors at 200 entries (demo-scale
    safeguard against a call that never gets stop/final). Fix round 2: the
    eviction must never pick the call_id currently being requested as its
    victim -- a plain FakeApp is enough here, no TestClient needed."""
    class FakeApp:
        pass

    app = FakeApp()
    app.state = types.SimpleNamespace()

    for i in range(200):
        call_state(app, f"k{i}")

    store = app.state.sidecar_detectors
    assert len(store) == 200

    call_state(app, "k0")

    assert "k0" in store
    assert len(store) <= 200
