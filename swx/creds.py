"""Normalize and verify visitor-entered SignalWire credentials.

Visitors paste their Space URL in every shape the SignalWire dashboard shows
it: 'https://demo.signalwire.com', with a trailing slash, with a path,
uppercase, or just the bare space name. Every consumer (guest-token minting,
the SDK REST client) needs the bare API host, so all credential intake
funnels through normalize() before storage.

The API token is never logged or included in any exception message.

normalize_space() also pins the host: only `<name>.signalwire.com` hosts are
accepted, so the server never issues a credentialed request (in validate())
to an arbitrary or internal address a visitor might paste in.
"""
import json
import re

import requests

SPACE_HELP = ("Enter your Space URL as it appears in your dashboard, like "
              "'demo.signalwire.com' (the https:// prefix is fine too).")

_HOST_RE = re.compile(
    r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")

# Shown instead of the visitor's value when echoing it would put a credential
# back on the screen. A visitor who pastes the whole "API Token Created" block
# into the Space field would otherwise see their own token in the 400 detail.
_UNSAFE_SPACE_HELP = (
    "That does not look like a Space host (for example demo.signalwire.com). "
    "If you pasted the whole block, use the paste box above instead.")


def _safe_to_echo(raw) -> bool:
    """True when the pasted value is plainly a host and safe to quote back.

    Withheld when the value is longer than 80 characters, carries an `=`,
    carries whitespace (which covers a multi-line block), or has no dot in it.
    That last rule is what keeps a lone pasted token out of the message: a
    token has no dot, so it is never quoted back even though it is short and
    has no separator. A plain typo such as 'demo.signalwire' still names
    itself, because it has one.

    Every test here is on the SHAPE of the whole field. Nothing matches a
    token pattern, checks a prefix, or assumes a length for a credential
    (signalwire/docs issue #679); the 80-character ceiling is a bound on what
    a Space host can reasonably be, not on what a token looks like.
    """
    text = str(raw or "")
    if len(text) > 80 or "=" in text or "." not in text:
        return False
    return not any(ch.isspace() for ch in text.strip())


def normalize_space(raw) -> str:
    """Reduce any pasted Space URL form to the bare API host.

    Raises ValueError with a visitor-facing message (the connect modal shows
    it verbatim) when the value cannot be a space host.
    """
    value = str(raw or "").strip().lower()
    # Scheme or protocol-relative prefix: keep only what follows.
    value = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value)
    if value.startswith("//"):  # protocol-relative form
        value = value[2:]
    # Path, query, or fragment: the host is everything before the first one.
    value = re.split(r"[/?#]", value, 1)[0]
    value = value.split(":", 1)[0]  # port
    value = value.rstrip(".")
    if value and "." not in value:
        # Bare space name ('demo') — complete it to the API host.
        value = f"{value}.signalwire.com"
    if not _HOST_RE.match(value):
        if not _safe_to_echo(raw):
            raise ValueError(_UNSAFE_SPACE_HELP)
        raise ValueError(f"'{raw}' does not look like a SignalWire Space. {SPACE_HELP}")
    if not value.endswith(".signalwire.com") or value.count(".") < 2:
        if not _safe_to_echo(raw):
            raise ValueError(_UNSAFE_SPACE_HELP)
        raise ValueError(
            f"'{raw}' is not a SignalWire Space host. {SPACE_HELP}")
    return value


def normalize(space, project_id, token) -> dict:
    """Normalize the three connect-form fields into a storable dict.

    Raises ValueError (with a visitor-facing message, never containing the
    token value) if any field is empty after stripping.
    """
    space_value = normalize_space(space)
    project_value = str(project_id or "").strip()
    if not project_value:
        raise ValueError("Project ID is required.")
    token_value = str(token or "").strip()
    if not token_value:
        raise ValueError("API token is required.")
    return {"space": space_value, "project_id": project_value, "token": token_value}


def validate(creds: dict) -> None:
    """Confirm the credentials work against the visitor's own space.

    Raises ValueError with a visitor-facing message on failure. Never
    includes the token in any exception message.
    """
    try:
        resp = requests.get(
            f"https://{creds['space']}/api/fabric/resources",
            params={"page_size": 1},
            auth=(creds["project_id"], creds["token"]),
            timeout=10)
    except (requests.ConnectionError, requests.Timeout):
        raise ValueError("Space unreachable. Check the Space URL.")
    if resp.status_code in (401, 403):
        raise ValueError(
            "SignalWire rejected these credentials. Tokens cannot be viewed "
            "again after creation, so if you copied an old one, create a "
            "new API token in the Dashboard and paste it here.")
    resp.raise_for_status()


# ---------------------------------------------------------------------------
# Pasting the Dashboard's env block
# ---------------------------------------------------------------------------
#
# The "API Token Created" dialog offers a copyable .ENV block and a
# "Download .env" button holding the same three lines. parse_env_block lets a
# visitor paste either one instead of retyping three fields.
#
# signalwire/docs issue #679: "Tokens should be treated as opaque strings.
# Nothing should parse a token, match it against a pattern, or assume a fixed
# length." So the decision of what a value IS comes from its KEY alone; the
# value itself is never inspected, only unwrapped from surrounding whitespace
# and one matching pair of quotes. The same rule covers the Project ID, which
# is a UUID today and need not stay one.
#
# The text is never logged and never echoed back to the visitor.

# The three names the Dashboard emits. Checked before the by-meaning rules so
# a block that also carries, say, SW_TOKEN from an older setup cannot win.
_EXACT_KEYS = {
    "SIGNALWIRE_SPACE": "space",
    "SIGNALWIRE_PROJECT_ID": "project_id",
    "SIGNALWIRE_API_TOKEN": "token",
}

# `KEY`, `export KEY`, `set KEY` (Windows). The name shape is checked, never
# the value, so a bare pasted token (no separator, or one that does not sit
# behind a key-shaped name) is ignored rather than guessed at.
_ENV_LINE_RE = re.compile(
    r"^(?:export\s+|set\s+)?([A-Za-z_][A-Za-z0-9_.\-]*)\s*([=:])\s*(.*)$",
    re.IGNORECASE)


def _field_for_key(key: str):
    """Map an env var NAME to one of our three fields, or None.

    Exact Dashboard names first, then by meaning. PROJECT is tested before
    SPACE/HOST/URL so a name carrying both (PROJECT_URL) lands on the project
    and never pollutes the Space field.
    """
    name = key.strip().upper()
    if name in _EXACT_KEYS:
        return _EXACT_KEYS[name], True
    if "PROJECT" in name:
        return "project_id", False
    if "TOKEN" in name or "API_KEY" in name or "APIKEY" in name:
        return "token", False
    if "SPACE" in name or "HOST" in name or "URL" in name:
        return "space", False
    return None


def _unwrap(value: str) -> str:
    """Strip surrounding whitespace and one MATCHING pair of quotes.

    Nothing inside the value is touched: no unescaping, no inline-comment
    stripping, no case folding. An opaque credential survives byte for byte.
    """
    out = str(value).strip()
    if len(out) >= 2 and out[0] == out[-1] and out[0] in ("'", '"'):
        out = out[1:-1]
    return out


def parse_env_block(text) -> dict:
    """Accept the Dashboard's copyable env block, or anything shaped like it.

    Handles `KEY=value`, `export KEY=value`, `KEY: value`, quoted values,
    Windows `set KEY=value`, a JSON object, and blank/comment lines. Maps by
    meaning, not by exact name: a key containing PROJECT -> project_id;
    TOKEN or API_KEY or APIKEY -> token; SPACE or HOST or URL (but not
    PROJECT) -> space. Returns only the keys it found. Never raises on junk;
    unknown lines are ignored. Never logs the text.
    """
    raw = str(text or "").lstrip("﻿")
    found: dict = {}
    exact_wins: dict = {}

    def take(key, value):
        mapped = _field_for_key(key)
        if not mapped:
            return
        field, is_exact = mapped
        value = _unwrap(value)
        if not value:
            return
        # An exact Dashboard name overrides an earlier by-meaning guess;
        # otherwise the first occurrence stands.
        if field in found and not (is_exact and not exact_wins.get(field)):
            return
        found[field] = value
        exact_wins[field] = is_exact

    stripped = raw.strip()
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
        except Exception:
            data = None
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(key, str) and isinstance(value, str):
                    take(key, value)
            return found

    # re.split, not str.splitlines(): splitlines() also breaks on \v, \f,
    # \x85 and the Unicode line separators, so it would read a value the JS
    # twin (which splits on /\r?\n/) reads as one line.
    for line in re.split(r"\r?\n", raw):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV_LINE_RE.match(line)
        if not m:
            continue
        take(m.group(1), m.group(3))
    return found
