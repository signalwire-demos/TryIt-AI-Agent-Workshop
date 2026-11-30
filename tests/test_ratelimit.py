from datetime import timedelta

from ratelimit import SlidingWindow


def test_under_limit_allows():
    w = SlidingWindow(limit=2, window=timedelta(minutes=1))
    assert w.check("k")
    w.hit("k")
    assert w.check("k")


def test_at_limit_blocks():
    w = SlidingWindow(limit=2, window=timedelta(minutes=1))
    w.hit("k"); w.hit("k")
    assert not w.check("k")


def test_window_expiry_frees_quota():
    w = SlidingWindow(limit=1, window=timedelta(seconds=0))
    w.hit("k")
    assert w.check("k")  # zero-length window: hits expire immediately


def test_keys_are_independent():
    w = SlidingWindow(limit=1, window=timedelta(minutes=1))
    w.hit("a")
    assert not w.check("a")
    assert w.check("b")
