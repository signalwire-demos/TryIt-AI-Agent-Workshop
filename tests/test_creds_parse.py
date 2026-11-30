"""parse_env_block: read the Dashboard's copyable env block.

The "API Token Created" dialog offers a three-line .ENV block and a
"Download .env" button:

    SIGNALWIRE_SPACE=<space>.signalwire.com
    SIGNALWIRE_PROJECT_ID=<uuid>
    SIGNALWIRE_API_TOKEN=swapi_<42 chars>

signalwire/docs issue #679 requires tokens stay opaque: nothing may match a
token against a pattern or assume a length. So the parser decides what a
value is from its KEY only, and hands the value back byte for byte apart
from surrounding whitespace and one matching pair of quotes. These tests
pin that: every fixture value below is obviously fake, and no assertion
here encodes a token shape.
"""
from pathlib import Path

from swx.creds import parse_env_block


TOKEN = "swapi_" + "x" * 36
PROJECT = "00000000-0000-0000-0000-000000000000"
SPACE = "example.signalwire.com"

DASHBOARD_BLOCK = (f"SIGNALWIRE_SPACE={SPACE}\n"
                   f"SIGNALWIRE_PROJECT_ID={PROJECT}\n"
                   f"SIGNALWIRE_API_TOKEN={TOKEN}\n")

ALL_THREE = {"space": SPACE, "project_id": PROJECT, "token": TOKEN}


def test_dashboard_block_exact_names():
    assert parse_env_block(DASHBOARD_BLOCK) == ALL_THREE


def test_export_prefix():
    text = (f"export SIGNALWIRE_SPACE={SPACE}\n"
            f"export SIGNALWIRE_PROJECT_ID={PROJECT}\n"
            f"export SIGNALWIRE_API_TOKEN={TOKEN}\n")
    assert parse_env_block(text) == ALL_THREE


def test_windows_set_prefix():
    text = (f"set SIGNALWIRE_SPACE={SPACE}\r\n"
            f"SET SIGNALWIRE_PROJECT_ID={PROJECT}\r\n"
            f"set SIGNALWIRE_API_TOKEN={TOKEN}\r\n")
    assert parse_env_block(text) == ALL_THREE


def test_colon_syntax():
    text = (f"SIGNALWIRE_SPACE: {SPACE}\n"
            f"SIGNALWIRE_PROJECT_ID: {PROJECT}\n"
            f"SIGNALWIRE_API_TOKEN: {TOKEN}\n")
    assert parse_env_block(text) == ALL_THREE


def test_quoted_values():
    text = (f'SIGNALWIRE_SPACE="{SPACE}"\n'
            f"SIGNALWIRE_PROJECT_ID='{PROJECT}'\n"
            f'SIGNALWIRE_API_TOKEN="{TOKEN}"\n')
    assert parse_env_block(text) == ALL_THREE


def test_unmatched_quote_is_kept():
    """Only a MATCHING pair is stripped; a lone quote is part of the value."""
    out = parse_env_block(f'SIGNALWIRE_API_TOKEN="{TOKEN}')
    assert out == {"token": f'"{TOKEN}'}


def test_json_object():
    text = ('{"SIGNALWIRE_SPACE": "%s",\n'
            ' "SIGNALWIRE_PROJECT_ID": "%s",\n'
            ' "SIGNALWIRE_API_TOKEN": "%s"}') % (SPACE, PROJECT, TOKEN)
    assert parse_env_block(text) == ALL_THREE


def test_json_with_unrelated_and_nested_keys():
    text = ('{"SIGNALWIRE_API_TOKEN": "%s", "retries": 3, '
            '"extra": {"SIGNALWIRE_SPACE": "nope.signalwire.com"}}') % TOKEN
    assert parse_env_block(text) == {"token": TOKEN}


def test_blank_and_comment_lines_ignored():
    text = (f"# API credentials\n\n"
            f"  \n"
            f"SIGNALWIRE_PROJECT_ID={PROJECT}\n"
            f"# SIGNALWIRE_API_TOKEN={TOKEN}\n")
    assert parse_env_block(text) == {"project_id": PROJECT}


def test_partial_block_returns_what_it_found():
    text = f"SIGNALWIRE_SPACE={SPACE}\nSIGNALWIRE_API_TOKEN={TOKEN}\n"
    assert parse_env_block(text) == {"space": SPACE, "token": TOKEN}


def test_block_with_no_recognised_keys():
    assert parse_env_block("FOO=bar\nDEBUG=1\nPORT=8080\n") == {}


def test_bare_token_is_not_a_block():
    """A visitor pasting only the token into the textarea must not have it
    land in some field by accident."""
    assert parse_env_block(TOKEN) == {}
    assert parse_env_block(f"  {TOKEN}  \n") == {}


def test_bare_space_url_is_not_a_block():
    assert parse_env_block(f"https://{SPACE}") == {}


def test_empty_and_junk_never_raise():
    for junk in ("", "   ", None, "=", "===", "{", "[1,2,3]", "\n\n\n",
                 "= = =", ":", "key:", "=value"):
        assert isinstance(parse_env_block(junk), dict)


def test_value_interior_is_untouched():
    """Surrounding whitespace goes; nothing inside the value is altered."""
    weird = "  a b=c#d'e\"f  "
    out = parse_env_block(f"SIGNALWIRE_API_TOKEN={weird}\n")
    assert out == {"token": "a b=c#d'e\"f"}


def test_empty_value_is_not_reported():
    text = f"SIGNALWIRE_SPACE=\nSIGNALWIRE_API_TOKEN={TOKEN}\n"
    assert parse_env_block(text) == {"token": TOKEN}


# ---- mapping by meaning (older or hand-written blocks) ----

def test_meaning_project():
    assert parse_env_block(f"PROJECT_ID={PROJECT}") == {"project_id": PROJECT}
    assert parse_env_block(f"SW_PROJECT={PROJECT}") == {"project_id": PROJECT}


def test_meaning_token():
    assert parse_env_block(f"SIGNALWIRE_TOKEN={TOKEN}") == {"token": TOKEN}
    assert parse_env_block(f"SW_API_KEY={TOKEN}") == {"token": TOKEN}
    assert parse_env_block(f"APIKEY={TOKEN}") == {"token": TOKEN}


def test_meaning_space():
    assert parse_env_block(f"SIGNALWIRE_SPACE_NAME={SPACE}") == {"space": SPACE}
    assert parse_env_block(f"SW_HOST={SPACE}") == {"space": SPACE}
    assert parse_env_block(f"SPACE_URL=https://{SPACE}") == {"space": f"https://{SPACE}"}


def test_project_wins_over_url_in_the_same_key():
    """PROJECT is checked before SPACE/HOST/URL, so a key carrying both
    lands on project_id and never pollutes the Space field."""
    assert parse_env_block("PROJECT_URL=abc") == {"project_id": "abc"}


def test_exact_name_beats_a_by_meaning_match():
    text = (f"SW_TOKEN=wrong-one\n"
            f"SIGNALWIRE_API_TOKEN={TOKEN}\n")
    assert parse_env_block(text) == {"token": TOKEN}


def test_first_by_meaning_match_wins():
    text = f"SW_TOKEN={TOKEN}\nOTHER_TOKEN=second\n"
    assert parse_env_block(text) == {"token": TOKEN}


def test_lowercase_keys_are_recognised():
    text = (f"signalwire_space={SPACE}\n"
            f"signalwire_project_id={PROJECT}\n"
            f"signalwire_api_token={TOKEN}\n")
    assert parse_env_block(text) == ALL_THREE


def test_downloaded_env_file_with_trailing_newline_and_bom():
    text = "﻿" + DASHBOARD_BLOCK + "\n"
    assert parse_env_block(text) == ALL_THREE


def test_returns_a_plain_dict_with_only_known_keys():
    out = parse_env_block(DASHBOARD_BLOCK + "UNRELATED=1\n")
    assert set(out) <= {"space", "project_id", "token"}


# ---- The paste textarea on all three credential surfaces ----
#
# Portal dialog (templates/_connect.html via GET /experiences), workshop
# connect drawer and workshop wizard (templates/workshop.html via GET /; the
# wizard markup lives in a JS template string, so it appears in the raw body
# even though the test client never runs it).

SUMMARY = "Paste your .env from the Dashboard"
HELP = ("Copy the .ENV block from the API Token Created dialog, or drop the "
        ".env file here.")
RECOMMENDED = "Recommended"
BANNED_WORDS = ("just ", "simply", "easily", "easy ", "straightforward")


def _paste_markup_present(body, textarea_id, panel_id):
    assert f'id="{panel_id}"' in body
    assert f'id="{textarea_id}"' in body
    assert SUMMARY in body
    assert HELP in body
    assert RECOMMENDED in body


def test_portal_dialog_has_paste_textarea(client):
    body = client.get("/experiences").text
    _paste_markup_present(body, "connect-block", "connect-paste")


def test_workshop_drawer_has_paste_textarea(client):
    body = client.get("/").text
    _paste_markup_present(body, "cd-block", "cd-paste")


def test_workshop_wizard_has_paste_textarea(client):
    body = client.get("/").text
    _paste_markup_present(body, "wiz-block", "wiz-paste")


def test_every_placeholder_shows_the_three_dashboard_names_with_fake_values(client):
    """Three surfaces, three placeholders, all obviously fake."""
    body = client.get("/").text + client.get("/experiences").text
    for name in ("SIGNALWIRE_SPACE=", "SIGNALWIRE_PROJECT_ID=",
                 "SIGNALWIRE_API_TOKEN="):
        assert body.count(name + {"SIGNALWIRE_SPACE=": SPACE,
                                  "SIGNALWIRE_PROJECT_ID=": PROJECT,
                                  "SIGNALWIRE_API_TOKEN=": TOKEN}[name]) >= 3, name


def test_paste_help_copy_rules():
    assert "—" not in HELP and "—" not in SUMMARY
    lowered = (HELP + " " + SUMMARY + " " + RECEIPT_TITLE + " " +
               RECEIPT_CHANGE + " " + PARTIAL_TAIL).lower()
    for word in BANNED_WORDS:
        assert word not in lowered, word
    for text in (RECEIPT_TITLE, RECEIPT_CHANGE, PARTIAL_TAIL):
        assert "—" not in text, text


def test_parse_the_placeholder_text_itself(client):
    """The placeholder is a working sample: running it through the parser
    yields exactly the three fake values it advertises."""
    assert parse_env_block("\n".join([
        f"SIGNALWIRE_SPACE={SPACE}",
        f"SIGNALWIRE_PROJECT_ID={PROJECT}",
        f"SIGNALWIRE_API_TOKEN={TOKEN}",
    ])) == ALL_THREE


def test_drop_handler_refuses_oversized_or_non_text_files():
    """The .env drop path reads a file the visitor dropped. It must refuse
    anything that is not a small text file BEFORE calling readAsText, so a
    stray video or binary is never pulled into memory. Static assertion: the
    parser twin has no server route to exercise it through."""
    source = (Path(__file__).resolve().parents[1] / "web" / "connect.js").read_text()
    assert "65536" in source
    assert "text/" in source
    # The guards sit ahead of the read, not after it. Anchored on the call
    # itself, since prose above it mentions the method by name.
    read_call = source.index("reader.readAsText(")
    assert source.index("65536") < read_call
    assert source.index("text/") < read_call


def test_crlf_line_endings():
    """A block copied on Windows, or read from a downloaded .env with CRLF
    endings, parses the same as one with bare newlines."""
    text = (f"SIGNALWIRE_SPACE={SPACE}\r\n"
            f"SIGNALWIRE_PROJECT_ID={PROJECT}\r\n"
            f"SIGNALWIRE_API_TOKEN={TOKEN}\r\n")
    assert parse_env_block(text) == ALL_THREE


def test_only_crlf_and_lf_split_lines():
    """Python and the JS twin must split identically. str.splitlines() also
    breaks on \\v, \\f and the Unicode line separators; /\\r?\\n/ does not, so
    those characters stay inside the value."""
    for sep in ("\v", "\f", "\x1c", "\x85", " "):
        out = parse_env_block(f"SIGNALWIRE_API_TOKEN=a{sep}b")
        assert out == {"token": f"a{sep}b"}, sep


# ---- The masked receipt (paste-first rebuild) ----
#
# A block that yields all three values swaps the textarea for a read-back:
# Space, Project and a MASKED token. The mask is display only, never a
# validity check (issue #679): first 10 characters, then dots, whatever the
# token's shape. Static assertions against web/connect.js -- the receipt is
# built in the browser, so there is no server route to exercise it through.

RECEIPT_TITLE = "Read from your .env"
RECEIPT_CHANGE = "Change"
PARTIAL_TAIL = " of 3 values. Fill in the rest below."
MASK_DOTS = "••••"


def _connect_js():
    return (Path(__file__).resolve().parents[1] / "web" / "connect.js").read_text()


def test_connect_js_exposes_a_mask_helper():
    source = _connect_js()
    assert "function maskCredToken(" in source
    assert MASK_DOTS in source
    # First ten characters and nothing more; no regex or length test decides
    # what a token "looks like".
    assert "slice(0, 10)" in source


def test_connect_js_builds_the_receipt():
    source = _connect_js()
    assert RECEIPT_TITLE in source or "cred-receipt" in source
    assert "cred-receipt" in source
    assert RECEIPT_CHANGE in source
    # Rows are Space / Project / Token, token masked.
    assert "maskCredToken(" in source


def test_connect_js_receipt_values_reach_the_dom_as_text():
    """Everything user-sourced is written with textContent; the receipt never
    builds markup from a pasted value."""
    source = _connect_js()
    receipt = source[source.index("function renderCredReceipt"):]
    receipt = receipt[:receipt.index("\n  }")]
    assert "innerHTML" not in receipt
    assert "textContent" in receipt


def test_connect_js_reports_a_partial_read():
    source = _connect_js()
    assert PARTIAL_TAIL in source
    assert "'Read '" in source or '"Read "' in source


def test_connect_js_marks_filled_fields_and_gates_the_button():
    source = _connect_js()
    assert "is-filled" in source
    # The submit control is disabled until all three values are present.
    assert "disabled" in source
    assert "updateCredGate" in source


def test_connect_js_exposes_a_reset_for_every_surface():
    source = _connect_js()
    assert "window.resetCredPaste" in source
