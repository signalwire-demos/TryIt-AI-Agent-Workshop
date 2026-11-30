"""The ghost banner must not assert billing impact it has not checked.

`is_ghost` is a local heuristic: ended_at IS NULL and started_at more than ten
minutes ago. "These keep billing and hold a channel" is a claim about the
platform, not about the row.

A row can look like a ghost for hours while the LaML API returns 404 for its
call_id and nothing is in-progress or ringing on the project. Such rows are
calls whose post-prompt never arrived, and nothing is billing.

A console an operator opens mid-event has to distinguish "a call is genuinely
stuck and costing money" from "the database has stale rows". Only the platform
can tell those apart, so ask it.
"""
import pytest

import admin.callcheck as cc

CREDS = {"space": "demo.signalwire.com", "project_id": "proj-1", "token": "tok-1"}


class _Resp:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _clear_cache():
    cc.reset_cache()
    yield
    cc.reset_cache()


def _stub(monkeypatch, by_id, record=None):
    def fake_get(url, **kwargs):
        call_id = url.rsplit("/", 1)[-1].removesuffix(".json")
        if record is not None:
            record.append((call_id, kwargs))
        return by_id.get(call_id, _Resp(404))
    monkeypatch.setattr(cc.requests, "get", fake_get)


# ------------------------------------------------------- status mapping

@pytest.mark.parametrize("platform_status", ["queued", "initiated", "ringing", "in-progress"])
def test_a_call_the_platform_still_has_up_is_live(monkeypatch, platform_status):
    _stub(monkeypatch, {"c1": _Resp(200, {"status": platform_status})})
    assert cc.verify(["c1"], CREDS) == {"c1": "live"}


@pytest.mark.parametrize("platform_status",
                         ["completed", "busy", "failed", "no-answer", "canceled"])
def test_a_terminal_platform_status_means_the_row_is_merely_stale(monkeypatch, platform_status):
    _stub(monkeypatch, {"c1": _Resp(200, {"status": platform_status})})
    assert cc.verify(["c1"], CREDS) == {"c1": "ended"}


def test_a_404_means_the_platform_has_no_such_call(monkeypatch):
    """What a stale ghost row returns. WebRTC legs never appear in the
    LaML call list either, so this is 'no record', not 'definitely never
    existed' -- the wording the console uses has to respect that."""
    _stub(monkeypatch, {})
    assert cc.verify(["ghost-1"], CREDS) == {"ghost-1": "no-record"}


def test_an_unrecognised_status_string_is_not_guessed_at(monkeypatch):
    _stub(monkeypatch, {"c1": _Resp(200, {"status": "something-new"})})
    assert cc.verify(["c1"], CREDS) == {"c1": "unknown"}


# --------------------------------------------- never break the console

def test_a_transport_failure_reports_unknown_rather_than_raising(monkeypatch):
    def boom(url, **kwargs):
        raise OSError("connection reset")
    monkeypatch.setattr(cc.requests, "get", boom)
    assert cc.verify(["c1"], CREDS) == {"c1": "unknown"}


def test_a_500_from_the_platform_reports_unknown(monkeypatch):
    _stub(monkeypatch, {"c1": _Resp(503)})
    assert cc.verify(["c1"], CREDS) == {"c1": "unknown"}


def test_without_credentials_nothing_is_claimed(monkeypatch):
    def boom(url, **kwargs):
        raise AssertionError("must not call the API with no credentials")
    monkeypatch.setattr(cc.requests, "get", boom)
    assert cc.verify(["c1"], None) == {"c1": "unknown"}


def test_every_request_is_bounded_by_a_timeout(monkeypatch):
    """The control room polls. One hung socket must not hang the page."""
    seen = []
    _stub(monkeypatch, {"c1": _Resp(200, {"status": "completed"})}, record=seen)
    cc.verify(["c1"], CREDS)
    assert seen[0][1]["timeout"] > 0


def test_requests_are_authenticated_as_the_project(monkeypatch):
    seen = []
    _stub(monkeypatch, {"c1": _Resp(200, {"status": "completed"})}, record=seen)
    cc.verify(["c1"], CREDS)
    assert seen[0][1]["auth"] == ("proj-1", "tok-1")


# -------------------------------------------------------------- volume

def test_repeat_lookups_inside_the_ttl_hit_the_cache(monkeypatch):
    """The board refreshes on a timer; each refresh must not re-ask for every
    open row."""
    seen = []
    _stub(monkeypatch, {"c1": _Resp(200, {"status": "completed"})}, record=seen)
    cc.verify(["c1"], CREDS)
    cc.verify(["c1"], CREDS)
    assert len(seen) == 1


def test_an_unknown_result_is_not_cached(monkeypatch):
    """A transient failure must not pin a row to 'unverified' for the TTL."""
    seen = []

    def flaky(url, **kwargs):
        seen.append(url)
        raise OSError("reset")
    monkeypatch.setattr(cc.requests, "get", flaky)

    cc.verify(["c1"], CREDS)
    cc.verify(["c1"], CREDS)
    assert len(seen) == 2


def test_the_number_of_lookups_per_call_is_capped(monkeypatch):
    """A database full of stale rows must not turn one page load into
    hundreds of API calls."""
    seen = []
    _stub(monkeypatch, {}, record=seen)
    ids = [f"c{i}" for i in range(cc.MAX_LOOKUPS + 25)]

    result = cc.verify(ids, CREDS)

    assert len(seen) == cc.MAX_LOOKUPS
    # Rows past the cap are reported as unchecked, not silently omitted.
    assert len(result) == len(ids)
    assert result[ids[-1]] == "unknown"
