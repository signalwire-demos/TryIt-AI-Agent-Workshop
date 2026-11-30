"""One coaching card per buyer turn, on screen within a second, on topic
(experiences/sidecar/fast_coach.py + routes/sidecar_api.py::_fast_pass)."""
import asyncio
import json
import re

import pytest

from tests.test_sidecar_events import _auth_header


def _drive(client, call_id, events, after=None):
    """Post `events` to the sink with one subscriber attached; `after(app)`
    runs inside the same loop (for tool calls). Returns every frame sent."""
    async def _run():
        app = client.app
        app.state.sidecar_loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=64)
        app.state.sidecar_subscribers = {queue: None}
        for event in events:
            client.post("/webhooks/sidecar/events",
                        json={"call_info": {"call_id": call_id}, "sidecar_event": event},
                        headers=_auth_header())
        if after:
            after(app)
        await asyncio.sleep(0)
        frames = []
        while not queue.empty():
            frames.append(json.loads(queue.get_nowait()))
        return frames
    return asyncio.run(_run())


def _buyer(text, **kw):
    return {"type": "utterance", "role": "local-caller", "content": text, **kw}


def _rep(text="Okay."):
    return {"type": "utterance", "role": "remote-caller", "content": text}


def _cards(frames):
    return [f for f in frames if f["type"] == "insight" and f.get("source") == "turn"]


# Buyer turns (the Jordan persona) that a generic coach answers with "Can you
# tell me more about what's behind that?" twice.
LIVE_PRICE_Q = ("Hi Alex, I appreciate the call. We're currently evaluating ACME for our "
                "renewal on September 15. They quoted us a much lower price than what we're "
                "paying now. What can you offer that would compete with that?")
LIVE_MATCH_Q = ("Currently, we have twenty seats and our monthly spend is around two thousand "
                "dollars. ACME quoted us fifteen hundred for the same service. How can you "
                "match or beat that?")
LIVE_VALUE_Q = "What specific features or benefits can you provide that would justify a higher price?"
LIVE_SUPPORT_Q = ("I'm looking for specific advantages that would make it worth the extra cost. "
                  "For instance, do you have better support response times or additional "
                  "features that ACME doesn't provide?")


def test_buyer_turn_gets_one_card_immediately(client):
    from experiences.sidecar import sample_data as sd
    frames = _drive(client, "ft-1", [_rep("Hi Jordan."), _buyer(LIVE_PRICE_Q)])
    cards = _cards(frames)
    assert len(cards) == 1
    assert cards[0]["content"] in sd.COACH_LINES["price"]
    assert cards[0]["turn_id"] == "ft-1:1" and cards[0]["replace"] is False
    assert isinstance(cards[0]["latency_ms"], int) and cards[0]["latency_ms"] < 1000
    # The card goes out ahead of the transcript frame that triggered it.
    assert frames.index(cards[0]) < next(i for i, f in enumerate(frames) if f["type"] == "utterance"
                                         and f.get("role") == "local-caller")


@pytest.mark.parametrize("text,kind", [
    (LIVE_PRICE_Q, "price"),
    (LIVE_MATCH_Q, "price"),
    (LIVE_VALUE_Q, "value"),
    (LIVE_SUPPORT_Q, "support"),
    ("That is a long contract. Why would we commit beyond a year?", "contract"),
    ("What would switching cost us in downtime and migration?", "switching"),
    ("That makes sense.", "positive"),
    ("Hmm.", "fallback"),
])
def test_the_buyers_last_question_decides_the_topic(text, kind):
    from experiences.sidecar.fast_coach import classify
    assert classify(text) == kind


def test_every_live_question_gets_an_answer_not_a_deflection(client):
    """The old fallback handed the rep "Can you tell me more about what's
    behind that?" for a buyer who had asked a direct question."""
    turns = []
    for q in (LIVE_PRICE_Q, LIVE_MATCH_Q, LIVE_VALUE_Q, LIVE_SUPPORT_Q):
        turns += [_rep(), _buyer(q)]
    lines = [c["content"] for c in _cards(_drive(client, "ft-2", turns))]
    assert len(lines) == 4 and len(set(lines)) == 4
    assert not any("what's behind" in line.lower() for line in lines)


def test_more_segments_in_the_same_turn_never_add_a_card(client):
    frames = _drive(client, "ft-3", [
        _rep(),
        _buyer("Hi Alex, thanks for calling."),            # fallback
        _buyer("ACME quoted us a lower price."),           # price: sharpen in place
        _buyer("Anyway, that is where we are."),           # fallback: no change
    ])
    cards = _cards(frames)
    assert [c["replace"] for c in cards] == [False, True]
    assert len({c["turn_id"] for c in cards}) == 1


def test_the_rep_replying_closes_the_turn(client):
    frames = _drive(client, "ft-4", [
        _rep(), _buyer(LIVE_PRICE_Q), _rep("Let me check."), _buyer(LIVE_VALUE_Q)])
    assert [c["turn_id"] for c in _cards(frames)] == ["ft-4:1", "ft-4:2"]


def test_a_long_gap_opens_a_new_turn_even_without_rep_speech(monkeypatch):
    """If the rep's leg is mislabelled as the buyer's, the card must not freeze."""
    from types import SimpleNamespace
    from experiences.sidecar import fast_coach as fc
    app = SimpleNamespace(state=SimpleNamespace())
    fc.rep_spoke(app, "g")
    first = fc.on_buyer_segment(app, "g", LIVE_PRICE_Q, 100.0)
    assert fc.on_buyer_segment(app, "g", "Mm.", 102.0) is None
    later = fc.on_buyer_segment(app, "g", LIVE_VALUE_Q, 100.0 + fc._NEW_TURN_GAP_S + 3)
    assert later["turn_id"] != first["turn_id"] and later["replace"] is False


def test_rep_speech_and_partials_never_make_a_card(client):
    frames = _drive(client, "ft-5", [
        _rep("Our pricing is competitive."),
        _buyer("ACME quoted", final=False),
    ])
    assert not _cards(frames)


def test_the_buyers_greeting_adopts_the_opener_instead_of_a_second_card(client):
    from experiences.sidecar import sample_data as sd
    frames = _drive(client, "ft-6", [{"type": "start"}, _buyer("Jordan Mills speaking.")])
    insights = [f for f in frames if f["type"] == "insight"]
    assert {f["content"] for f in insights} == {sd.opener()}


def test_model_insights_stay_off_the_hero(client):
    frames = _drive(client, "ft-7", [
        _rep(), _buyer(LIVE_PRICE_Q),
        {"type": "insight", "content": "Ask: \"How many seats?\""},
        {"type": "tool_call", "name": "insight", "args": "{\"content\": \"x\"}"},
    ])
    assert len([f for f in frames if f["type"] == "insight"]) == 1
    assert len([f for f in frames if f["type"] == "coach_note"]) == 2
    assert not [f for f in frames if f["type"] == "tool_call" and f.get("name") == "insight"]


def test_model_insights_can_be_switched_back_on(client, monkeypatch):
    monkeypatch.setenv("SIDECAR_MODEL_INSIGHTS", "1")
    frames = _drive(client, "ft-8", [{"type": "insight", "content": "Ask: \"Seats?\""}])
    assert [f["content"] for f in frames if f["type"] == "insight"] == ["Ask: \"Seats?\""]


def test_tools_no_longer_push_a_second_card(client):
    from experiences.sidecar.agent import SidecarCoachAgent
    agent = SidecarCoachAgent()

    def tools(app):
        agent._showcase_app = app
        agent._tool_get_next_move({"stage": "closing"}, {"call_id": "ft-9"})
        agent._tool_lookup_competitor({"competitor": "ACME"}, {"call_id": "ft-9"})

    frames = _drive(client, "ft-9", [_rep(), _buyer(LIVE_PRICE_Q)], after=tools)
    assert len([f for f in frames if f["type"] == "insight"]) == 1


def test_timing_log_records_each_stage(client, tmp_path, monkeypatch):
    path = tmp_path / "timing.jsonl"
    monkeypatch.setenv("SIDECAR_TIMING_LOG", str(path))
    _drive(client, "ft-10", [
        _rep(), _buyer("Hi."), _buyer("Price is my worry."),
        {"type": "tool_call", "name": "get_next_move", "args": "{}"},
        {"type": "insight", "content": "Anchor on total cost."},
        {"type": "insight", "content": "A second insight, same turn."},
    ])
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["stage"] for r in rows] == ["turn_line", "turn_refine", "coach_tool_call", "coach_insight"]
    assert all(r["call_id"] == "ft-10" and r["turn"] == 1 for r in rows)
    assert [r["ms"] for r in rows] == sorted(r["ms"] for r in rows)


def test_call_end_drops_state(client):
    _drive(client, "ft-11", [_buyer("Hi."), {"type": "stop"}])
    assert "ft-11" not in getattr(client.app.state, "sidecar_fast", {})


# ------------------------------------------------------- one set of facts

def test_every_figure_the_coach_quotes_is_a_scenario_fact():
    from experiences.sidecar import sample_data as sd
    facts = " ".join(str(v) for v in sd.SCENARIO.values())
    for lines in sd.COACH_LINES.values():
        for line in lines:
            for figure in re.findall(r"\$[\d,]+", line):
                assert figure in facts, f"{figure} in {line!r} is not in SCENARIO"


def test_the_buyer_prompt_carries_the_same_facts(tmp_path):
    from tests.test_sidecar import make_customer
    from experiences.sidecar import sample_data as sd
    swml = make_customer(tmp_path)._render_swml()
    for key in ("current_monthly", "acme_quote_monthly"):
        assert sd.SCENARIO[key] in swml
    assert str(sd.SCENARIO["seats"]) in swml


def test_the_buyer_waits_long_enough_for_the_rep_to_read(tmp_path):
    from tests.test_sidecar import make_customer
    swml = json.loads(make_customer(tmp_path)._render_swml())
    ai = next(v["ai"] for v in swml["sections"]["main"] if "ai" in v)
    assert ai["params"]["attention_timeout"] == 30000


def test_coach_lines_obey_brand_rules():
    from experiences.sidecar import sample_data as sd
    banned = (" just ", " simply ", " easy ", " easily ", " straightforward ")
    for lines in sd.COACH_LINES.values():
        for text in lines:
            assert text.startswith(("Say: ", "Ask: ")), text
            assert "—" not in text and "--" not in text, text
            padded = f" {text.lower()} "
            assert not [w for w in banned if w in padded], text
            for sentence in filter(None, (s.strip() for s in text.split(". "))):
                assert len(sentence.split()) < 26, sentence
