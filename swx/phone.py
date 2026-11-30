"""Phone-number normalization for visitor-typed dial targets.

Visitors type numbers every way imaginable; reduce the common forms to
E.164 and reject the rest with a message the UI shows verbatim."""
import re

_PHONE_HELP = ("Enter your number like +1 555 123 4567 — "
               "we format the rest.")
_E164_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")


def normalize_phone(raw) -> str:
    value = re.sub(r"[\s().\-]", "", str(raw or ""))
    if value.startswith("00"):  # international dial prefix form
        value = "+" + value[2:]
    if not value.startswith("+") and value.isascii():
        digits = value
        if digits.isdigit() and len(digits) == 10:
            value = "+1" + digits
        elif digits.isdigit() and len(digits) == 11 and digits[0] == "1":
            value = "+" + digits
    if not _E164_RE.match(value):
        raise ValueError(f"That doesn't look like a valid phone number. {_PHONE_HELP}")
    return value
