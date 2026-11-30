from experiences.registry import EXPERIENCES

BANNED = ("just ", "simply", "easy", "easily", "straightforward")


def test_every_experience_has_feature_callout():
    for e in EXPERIENCES:
        feats = e.get("features")
        assert isinstance(feats, list) and 2 <= len(feats) <= 4, e["key"]
        for f in feats:
            assert f.get("label") and f.get("body"), e["key"]
        assert e.get("positioning"), e["key"]


def test_feature_copy_is_brand_clean():
    for e in EXPERIENCES:
        blobs = [e["positioning"]] + [f["label"] for f in e["features"]] \
            + [f["body"] for f in e["features"]]
        for text in blobs:
            assert "—" not in text and "--" not in text, (e["key"], text)
            low = text.lower()
            for w in BANNED:
                assert w not in low, (e["key"], w, text)


def test_every_experience_has_say_this_and_code_answers():
    # Homepage index cards (mockup C's "spec sheet" pairing): a caller quote
    # plus the code chip that answers it. Registry-driven, so every entry
    # must carry both, live demo or hosted link-out alike.
    for e in EXPERIENCES:
        assert isinstance(e.get("say_this"), str) and e["say_this"], e["key"]
        assert isinstance(e.get("code_answers"), str) and e["code_answers"], e["key"]


def test_say_this_copy_is_brand_clean():
    # code_answers is a mono code chip (function calls, arrows), exempt from
    # prose rules the same way existing snippet/tools.source fields are.
    for e in EXPERIENCES:
        text = e["say_this"]
        assert "—" not in text and "--" not in text, (e["key"], text)
        low = text.lower()
        for w in BANNED:
            assert w not in low, (e["key"], w, text)
