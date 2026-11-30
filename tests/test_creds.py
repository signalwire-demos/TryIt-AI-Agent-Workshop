import pytest

from swx import creds


def test_normalize_space_forms():
    from swx.creds import normalize_space
    assert normalize_space("https://demo.signalwire.com/") == "demo.signalwire.com"
    assert normalize_space("Demo.SignalWire.com/dashboard?x=1") == "demo.signalwire.com"
    assert normalize_space("demo") == "demo.signalwire.com"
    with pytest.raises(ValueError):
        normalize_space("not a host!!")


@pytest.mark.parametrize("bad", [
    "169.254.169.254", "10.0.0.8", "internal.corp.example",
    "evil.com", "signalwire.com.evil.com", "https://metadata.google.internal",
])
def test_non_signalwire_hosts_rejected(bad):
    with pytest.raises(ValueError):
        creds.normalize_space(bad)


def test_signalwire_hosts_accepted():
    assert creds.normalize_space("demo.signalwire.com") == "demo.signalwire.com"
    assert creds.normalize_space("https://demo.signalwire.com/") == "demo.signalwire.com"
    assert creds.normalize_space("demo") == "demo.signalwire.com"


def test_normalize_space_more_pasted_forms():
    from swx.creds import normalize_space
    assert normalize_space("https://demo") == "demo.signalwire.com"
    assert normalize_space("demo.signalwire.com//") == "demo.signalwire.com"
    assert normalize_space("HTTPS://Demo.SignalWire.com:443/dash") == "demo.signalwire.com"
    assert normalize_space(" demo.signalwire.com ") == "demo.signalwire.com"


def test_validate_maps_errors(monkeypatch):
    import requests
    from swx import creds

    class R401:
        status_code = 401
        def raise_for_status(self): pass
    monkeypatch.setattr(requests, "get", lambda *a, **k: R401())
    with pytest.raises(ValueError, match="rejected"):
        creds.validate({"space": "x.signalwire.com", "project_id": "p", "token": "t"})

    def boom(*a, **k):
        raise requests.ConnectionError()
    monkeypatch.setattr(requests, "get", boom)
    with pytest.raises(ValueError, match="unreachable"):
        creds.validate({"space": "x.signalwire.com", "project_id": "p", "token": "t"})


def test_space_error_never_echoes_a_pasted_block():
    """A visitor who pastes the whole "API Token Created" block into the
    Space field must not get their own token back on screen in the 400."""
    token = "swapi_" + "x" * 36
    block = ("SIGNALWIRE_SPACE=example.signalwire.com\n"
             "SIGNALWIRE_PROJECT_ID=00000000-0000-0000-0000-000000000000\n"
             f"SIGNALWIRE_API_TOKEN={token}\n")
    with pytest.raises(ValueError) as excinfo:
        creds.normalize_space(block)
    message = str(excinfo.value)
    assert "swapi_" not in message
    assert token not in message
    assert "00000000" not in message
    assert "use the paste box above instead" in message
    assert "—" not in message


@pytest.mark.parametrize("raw", [
    "SIGNALWIRE_SPACE=demo.signalwire.com",   # carries an `=`
    "demo.signalwire.com extra",              # carries whitespace
    "a\nb",                                   # multi-line
    "x" * 75 + ".evil.com",                   # longer than 80 chars
])
def test_unsafe_space_values_are_withheld_from_the_message(raw):
    with pytest.raises(ValueError) as excinfo:
        creds.normalize_space(raw)
    message = str(excinfo.value)
    assert raw not in message
    assert "does not look like a Space host" in message


def test_short_single_line_space_is_still_quoted_back():
    """The ordinary typo path is unchanged: a short value still names itself
    so the visitor can see what the server read."""
    with pytest.raises(ValueError) as excinfo:
        creds.normalize_space("evil.com")
    assert "evil.com" in str(excinfo.value)


def test_space_error_never_echoes_a_lone_pasted_token():
    """A token pasted into the Space field is short, single-line, and has no
    `=`. What keeps it out of the message is that it has no dot."""
    token = "swapi_" + "x" * 42
    with pytest.raises(ValueError) as excinfo:
        creds.normalize_space(token)
    message = str(excinfo.value)
    assert "swapi_" not in message
    assert "xxxx" not in message
    assert "does not look like a Space host" in message


def test_plain_typo_with_a_dot_still_echoes():
    """The withhold rule must not swallow the ordinary correction path."""
    with pytest.raises(ValueError) as excinfo:
        creds.normalize_space("demo.signalwire")
    assert "demo.signalwire" in str(excinfo.value)
