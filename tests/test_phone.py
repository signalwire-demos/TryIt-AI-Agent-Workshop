import pytest

from swx.phone import normalize_phone


def test_already_e164_passes_through():
    assert normalize_phone("+13125550100") == "+13125550100"


def test_punctuation_and_spaces_stripped():
    assert normalize_phone("+1 (312) 555-0100") == "+13125550100"


def test_ten_digit_us_gets_plus_one():
    assert normalize_phone("3125550100") == "+13125550100"


def test_eleven_digit_leading_one_gets_plus():
    assert normalize_phone("13125550100") == "+13125550100"


def test_international_with_plus_kept():
    assert normalize_phone("+442071838750") == "+442071838750"


@pytest.mark.parametrize("bad", ["", "555-0100", "+1234", "31255501000000", "not a number"])
def test_bad_forms_raise_with_visitor_message(bad):
    with pytest.raises(ValueError) as e:
        normalize_phone(bad)
    assert "number" in str(e.value).lower()


def test_international_dial_prefix_00_form():
    assert normalize_phone("00442071838750") == "+442071838750"


def test_plus_after_00_prefix_raises():
    with pytest.raises(ValueError) as e:
        normalize_phone("+00123456789")
    assert "number" in str(e.value).lower()


@pytest.mark.parametrize("bad", [
    "٣١٢٥٥٥٠١٠٠",  # Arabic-Indic digits
    "３１２５５５０１００",  # full-width digits
])
def test_non_ascii_digits_raise_with_visitor_message(bad):
    with pytest.raises(ValueError) as e:
        normalize_phone(bad)
    assert "number" in str(e.value).lower()


def test_callme_normalizes_ten_digit_input(client, monkeypatch):
    """10-digit input is accepted and dialed as +1...; uses the connected-space
    fixture pattern from tests/test_token_byo.py."""
    from tests.test_token_byo import _connect
    _connect(client, monkeypatch)
    posted = {}

    class _R:
        status_code = 200

    def fake_post(url, json=None, auth=None, headers=None, timeout=None):
        posted.update(json["params"])
        return _R()

    import routes.workshop_api as wapi
    monkeypatch.setattr(wapi.requests, "post", fake_post)
    monkeypatch.setattr(wapi.provision, "client_for", lambda c: type("F", (), {
        "phone_numbers": type("P", (), {"list": staticmethod(lambda: {"data": [{"number": "+15550001111"}]})})()})())
    r = client.post("/api/workshop/callme", json={"phone": "(312) 555-0100"})
    assert r.status_code == 200
    assert posted["to"] == "+13125550100"


def test_callme_rejects_unfixable_number(client, monkeypatch):
    from tests.test_token_byo import _connect
    _connect(client, monkeypatch)
    r = client.post("/api/workshop/callme", json={"phone": "555-0100"})
    assert r.status_code == 400
    assert "number" in r.json()["detail"].lower()
