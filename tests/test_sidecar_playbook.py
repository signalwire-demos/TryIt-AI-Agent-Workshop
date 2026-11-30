"""Playbook data behind get_next_move and the connect-time opener."""
import pytest

from experiences.sidecar import sample_data as sd

STAGES = ("opening", "discovery", "objection", "pricing", "closing", "wrapup")


@pytest.mark.parametrize("stage", STAGES)
def test_every_stage_has_a_line_to_say(stage):
    move = sd.next_move(stage)
    assert move["stage"] == stage
    assert move["say"].strip()
    assert move["why"].strip()


def test_unknown_stage_falls_back_to_discovery_instead_of_raising():
    """The model picks this string freely. A typo must not cost the rep their
    line for that turn."""
    assert sd.next_move("not-a-real-stage")["stage"] == sd.DEFAULT_STAGE


@pytest.mark.parametrize("junk", ["", "   ", None])
def test_blank_stage_falls_back(junk):
    assert sd.next_move(junk)["stage"] == sd.DEFAULT_STAGE


def test_stage_matching_is_case_and_space_insensitive():
    assert sd.next_move("  OPENING ")["stage"] == "opening"


def test_opener_names_the_buyer_and_their_company():
    """The opener is read aloud cold, so it has to be specific."""
    line = sd.opener()
    assert sd.BUYER["first_name"] in line
    assert sd.ACCOUNTS[sd.BUYER["account_id"]]["name"] in line


def test_opener_cites_the_real_renewal_month():
    """Both legs read APER-001, so the opener cannot contradict the buyer or
    what get_account_status returns later in the same call."""
    from datetime import datetime
    acct = sd.ACCOUNTS[sd.BUYER["account_id"]]
    assert datetime.fromisoformat(acct["renewal_date"]).strftime("%B") in sd.opener()


def test_playbook_copy_obeys_brand_rules():
    banned = (" just ", " simply ", " easy ", " easily ", " straightforward ")
    texts = [sd.opener()]
    for move in sd.PLAYBOOK.values():
        texts += [move["say"], move["why"]]
    for text in texts:
        assert "—" not in text and "--" not in text, text
        padded = f" {text.lower()} "
        for word in banned:
            assert word not in padded, f"{word!r} in {text!r}"
        for sentence in filter(None, (s.strip() for s in text.split(". "))):
            assert len(sentence.split()) < 26, sentence


def test_renewal_dates_are_in_the_future():
    """The opener says the renewal is "coming up"; a fixed date went stale
    and had the rep citing a renewal that had already passed."""
    from datetime import date
    for acct in sd.ACCOUNTS.values():
        assert date.fromisoformat(acct["renewal_date"]) > date.today(), acct["name"]
