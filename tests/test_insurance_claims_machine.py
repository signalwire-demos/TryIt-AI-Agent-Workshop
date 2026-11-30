"""The auto claim state machine: order, validation, safety rule, review, filing."""
import re
import threading
import time

import pytest

from experiences.insurance_claims import claim as C
from experiences.insurance_claims.legs import MAX_AGE_SECONDS

ANSWERS = {"safe": "yes", "injuries": "no", "when": "Today", "where": "Main St and 3rd",
           "what_happened": "A car hit me from behind", "drivable": "yes",
           "other_party": "I have their info", "police": "no", "photos": "Text me an upload link"}


def fill(store, cid="chat-a", upto=None, **over):
    for fid in C.FIELD_IDS:
        if fid == upto:
            break
        r = store.record(cid, fid, over.get(fid, ANSWERS[fid]))
        assert r.ok, (fid, r.text)


def test_fields_are_asked_in_the_specified_order():
    assert C.FIELD_IDS == ["safe", "injuries", "when", "where", "what_happened", "drivable",
                           "other_party", "police", "photos"]
    store = C.ClaimStore()
    seen = []
    for fid in C.FIELD_IDS:
        seen.append(store.state("c")["next"]["field"])
        store.record("c", fid, ANSWERS[fid])
    assert seen == C.FIELD_IDS


def test_state_shape_for_a_fresh_claim():
    st = C.ClaimStore().state("nothing-yet")
    assert st["alert"] is None and st["claim"] is None
    assert [f["status"] for f in st["fields"]] == ["current"] + ["pending"] * 8
    assert st["next"] == {"field": "safe", "question": "Is everyone safe right now?", "ui": {"type": "yesno"}}


def test_out_of_order_answer_is_refused_with_the_field_to_ask():
    store = C.ClaimStore()
    r = store.record("c", "where", "Main St")
    assert not r.ok and "Is everyone safe right now?" in r.text
    assert store.state("c")["fields"][3]["status"] == "pending"


@pytest.mark.parametrize("text,want", [("yes", "yes"), ("Yeah", "yes"), ("yep!", "yes"), ("nope", "no"),
                                      ("No one was hurt", "no"), ("not really", "no"), ("Yes please", "yes")])
def test_yesno_accepts_natural_answers(text, want):
    stored, why = C.normalize(C.BY_ID["injuries"], text)
    assert stored["value"] == want, why


def test_yesno_refuses_a_non_answer():
    store = C.ClaimStore()
    r = store.record("c", "safe", "banana")
    assert not r.ok and "Ask again" in r.text
    assert store.state("c")["fields"][0]["status"] == "current"


@pytest.mark.parametrize("text,want", [
    ("Rear-ended by another car", "Rear-ended by another car"),
    ("he rear ended me", "Rear-ended by another car"),
    ("I backed into a pole... no wait, I hit another car", "Hit an object or animal"),
    ("it was a hit and run", "Hit-and-run"),
    ("my car was parked", "Hit while parked"),
    ("a deer jumped out", "Hit an object or animal"),
    ("big hail storm", "Weather or hail"),
    ("something odd happened", "Other"),
])
def test_select_maps_free_text_to_the_closest_option_or_other(text, want):
    stored, _ = C.normalize(C.BY_ID["what_happened"], text)
    assert stored["value"] == want


def test_select_other_keeps_the_visitors_words_in_the_display():
    stored, _ = C.normalize(C.BY_ID["what_happened"], "a bird flew in the window")
    assert stored["value"] == "Other" and "bird" in stored["display"]


def test_choice_maps_or_refuses():
    f = C.BY_ID["other_party"]
    assert C.normalize(f, "they drove off")[0]["value"] == "They left or I don't have it"
    assert C.normalize(f, "I don't have it")[0]["value"] == "They left or I don't have it"
    assert C.normalize(f, "just my car")[0]["value"] == "No other vehicle"
    assert C.normalize(f, "we exchanged everything")[0]["value"] == "I have their info"
    assert C.normalize(f, "purple")[0] is None
    p = C.BY_ID["photos"]
    assert C.normalize(p, "I'll send them later")[0]["value"] == "I'll add photos later"
    assert C.normalize(p, "now")[0]["value"] == "Text me an upload link"


def test_datetime_stores_raw_and_an_iso_when_the_browser_sends_one():
    f = C.BY_ID["when"]
    assert C.normalize(f, "around lunchtime")[0] == {"value": "around lunchtime", "display": "Around lunchtime",
                                                     "iso": None}
    got = C.normalize(f, "2025-11-09T14:30")[0]
    assert got["value"] == "2025-11-09T14:30" and got["iso"] == "2025-11-09T14:30"
    assert got["display"] == "Nov 9, 2025, 2:30 PM"
    assert C.normalize(f, "Yesterday")[0]["iso"] and C.normalize(f, "2025-13-45")[0]["iso"] is None


def test_text_is_trimmed_and_capped_and_empty_is_refused():
    stored, _ = C.normalize(C.BY_ID["where"], "   Main    St \n 3rd  " + "x" * 400)
    assert stored["value"].startswith("Main St 3rd") and len(stored["value"]) == C.MAX_VALUE
    assert C.normalize(C.BY_ID["where"], "   ")[0] is None


def test_safety_alert_fires_and_a_later_yes_clears_it():
    store = C.ClaimStore()
    r = store.record("c", "safe", "no")
    assert r.ok and C.SAFETY_ALERT in r.text and "wait" in r.text
    st = store.state("c")
    assert st["alert"] == {"level": "danger", "text": C.SAFETY_ALERT}
    assert st["next"]["field"] == "safe"  # paused until everyone is safe
    store.record("c", "safe", "yes, we are okay now")
    assert store.state("c")["alert"] is None


def test_each_answer_returns_the_next_question():
    store = C.ClaimStore()
    r = store.record("c", "safe", "yes")
    assert r.text == "Recorded. Next ask: Was anyone injured, even slightly?"


def test_correcting_a_recorded_field_replaces_it_and_keeps_the_order():
    store = C.ClaimStore()
    fill(store, upto="police")
    store.record("chat-a", "where", "Oak Ave")
    st = store.state("chat-a")
    assert st["fields"][3]["display"] == "Oak Ave" and st["next"]["field"] == "police"


def test_review_step_then_confirm_then_file():
    store = C.ClaimStore()
    fill(store)
    st = store.state("chat-a")
    assert st["next"]["field"] == "confirm" and st["next"]["ui"] == {"type": "yesno"}
    assert "Main St and 3rd" in st["next"]["summary"]
    assert all(f["status"] == "done" for f in st["fields"])
    assert store.record("chat-a", "confirm", "yes").ok
    r = store.file("chat-a")
    assert r.ok and re.search(r"HP-\d{6}-\d{4}", r.text)
    st = store.state("chat-a")
    assert st["next"] is None and st["claim"]["number"].startswith("HP-")


def test_confirm_no_asks_what_to_change_and_a_correction_returns_to_review():
    store = C.ClaimStore()
    fill(store)
    r = store.record("chat-a", "confirm", "no")
    assert r.ok and "Which detail would you like to change?" in r.text
    st = store.state("chat-a")
    assert st["next"]["field"] == "change"
    assert st["next"]["ui"]["options"] == [f.label for f in C.FIELDS]
    store.record("chat-a", "police", "yes")
    assert store.state("chat-a")["next"]["field"] == "confirm"
    assert store.file("chat-a").ok is False            # the earlier yes was not given: still needs one


def test_file_claim_refuses_until_complete_and_confirmed():
    store = C.ClaimStore()
    assert not store.file("c").ok
    fill(store, "c", upto="photos")
    r = store.file("c")
    assert not r.ok and "Photos" in r.text
    store.record("c", "photos", "later")
    r = store.file("c")
    assert not r.ok and "confirmed" in r.text
    assert store.state("c")["claim"] is None


def test_claim_number_format_next_steps_and_idempotent_filing():
    store = C.ClaimStore()
    fill(store, drivable="no")
    store.record("chat-a", "confirm", "yes")
    store.file("chat-a")
    claim = store.state("chat-a")["claim"]
    assert re.fullmatch(r"HP-\d{6}-\d{4}", claim["number"])
    assert claim["number"][3:9] == time.strftime("%y%m%d")
    assert C.TOW_STEP in claim["next_steps"] and claim["filed_at"]
    assert store.file("chat-a").text.count(claim["number"]) == 1       # same number again
    assert store.state("chat-a")["claim"]["number"] == claim["number"]
    assert not store.record("chat-a", "where", "x").ok                 # frozen once filed


def test_no_tow_step_when_the_car_drives():
    store = C.ClaimStore()
    fill(store)
    store.record("chat-a", "confirm", "yes")
    store.file("chat-a")
    assert C.TOW_STEP not in store.state("chat-a")["claim"]["next_steps"]


def test_legs_of_one_conversation_share_a_claim():
    store = C.ClaimStore()
    store.record("chat-x", "safe", "yes")
    assert store.state("chat-x.2")["fields"][0]["status"] == "done"
    assert store.state("chat-y")["fields"][0]["status"] == "current"


def test_claims_are_pruned_by_age_and_count(monkeypatch):
    store = C.ClaimStore()
    store.record("old", "safe", "yes")
    store._touched["old"] -= MAX_AGE_SECONDS + 1
    store.record("new", "safe", "yes")
    assert "old" not in store._claims and "new" in store._claims
    store = C.ClaimStore()
    monkeypatch.setattr(C, "MAX_ROOTS", 3)
    for i in range(5):
        store.record(f"r{i}", "safe", "yes")
        store._touched[f"r{i}"] = time.time() - 100 + i
    store.state("r4")
    assert set(store._claims) == {"r2", "r3", "r4"}


def test_concurrent_records_do_not_corrupt_state():
    store = C.ClaimStore()
    barrier = threading.Barrier(16)

    def go(i):
        barrier.wait()
        store.record(f"conv-{i % 4}", "safe", "yes")
        store.state(f"conv-{i % 4}")
        store.record(f"conv-{i % 4}", "injuries", "no")

    threads = [threading.Thread(target=go, args=(i,)) for i in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    for i in range(4):
        st = store.state(f"conv-{i}")
        assert [f["status"] for f in st["fields"][:2]] == ["done", "done"] and st["next"]["field"] == "when"


@pytest.mark.parametrize("text, expected", [
    ("someone rear-ended me at a red light", "Rear-ended by another car"),
    ("rear-ended", "Rear-ended by another car"),
    ("my car got flooded", "Weather or hail"),
    ("a guy hit my car while it was parked", "Hit while parked"),
])
def test_free_text_matches_option_with_word_endings(text, expected):
    from experiences.insurance_claims.claim import BY_ID, normalize
    stored, why = normalize(BY_ID["what_happened"], text)
    assert stored and stored["value"] == expected, (text, stored, why)


def test_review_summary_reads_as_one_plain_sentence():
    from experiences.insurance_claims.claim import ClaimStore
    store, cid = ClaimStore(), "chat-summary"
    for f, v in [("safe", "yes"), ("injuries", "no"), ("when", "today"), ("where", "Lamar Blvd, Austin"),
                 ("what_happened", "rear-ended"), ("drivable", "no"), ("other_party", "no other vehicle"),
                 ("police", "yes"), ("photos", "later")]:
        store.record(cid, f, v)
    summary = store.state(cid)["next"]["summary"]
    assert summary == ("Today at Lamar Blvd, Austin, you were rear-ended by another car; no one was hurt, "
                       "the car needs a tow, and a police report was filed.")


def test_not_safe_pauses_the_claim_until_safe():
    from experiences.insurance_claims.claim import ClaimStore
    store, cid = ClaimStore(), "chat-unsafe"
    assert store.record(cid, "safe", "no").ok
    st = store.state(cid)
    assert st["alert"] and st["alert"]["level"] == "danger"
    assert st["next"]["field"] == "safe" and st["next"]["ui"]["options"] == ["Yes, we're safe now", "Not yet"]
    assert [f["status"] for f in st["fields"]][:2] == ["current", "pending"]
    refused = store.record(cid, "injuries", "no")
    assert not refused.ok and "not safe" in refused.text
    assert store.record(cid, "safe", "Not yet").ok and store.state(cid)["next"]["field"] == "safe"
    assert store.record(cid, "safe", "Yes, we're safe now").ok
    st = store.state(cid)
    assert st["alert"] is None and st["fields"][0]["status"] == "done" and st["next"]["field"] == "injuries"
