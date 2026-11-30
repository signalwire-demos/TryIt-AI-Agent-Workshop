"""Competitor alerts card on the Sales Copilot page.

The server broadcasts two frame kinds over the existing /api/sidecar/stream
SSE that app.js already consumes: `competitor_alert` (a competitor was named,
possibly mid-sentence) and `competitor_alert_position` (an update to how many
more words are coming before the mention is confirmed). Neither type existed
when the frame contract was first written, so frameKind() must name them and
the dispatch in init() must route them instead of letting them fall through
to 'unknown', which the module treats as accounted-for-but-silent.
"""


def test_partial_has_alerts_card(client):
    html = client.get("/experiences/sidecar/partial").text
    assert 'id="competitor-alerts"' in html
    assert "Competitor alerts" in html


def test_module_handles_alert_frames():
    src = open("web/sidecar/app.js").read()
    assert "case 'competitor_alert':" in src
    assert "case 'competitor_alert_position':" in src
    assert "words_to_come" in src
    assert "data-alert-name" in src


def test_position_alert_matches_only_the_exact_key():
    """positionAlert() must not fall back to matching by name alone when no
    row has the exact alert key, or a dropped or reordered frame could
    silently overwrite the wrong mention's countdown. A miss on the exact key
    must no-op."""
    src = open("web/sidecar/app.js").read()
    assert '[data-alert-name="' not in src
    assert "|| alertsEl.querySelector" not in src


def test_words_label_is_singularized_and_shared():
    src = open("web/sidecar/app.js").read()
    assert "function wordsLabel(" in src
    assert "more word to come" in src
    assert "more words to come" in src
    # Both renderers go through the one helper rather than each spelling out
    # their own pluralization, so the wording can't drift between them.
    assert src.count("wordsLabel(") >= 3


def test_add_alert_upserts_rather_than_duplicating():
    """The coach's flag_competitor tool re-broadcasts an
    alert the detector already reported, carrying the original `at` (so the
    same alertKey) with `sources` grown to ["local", "swaig"]. addAlert must
    refresh that row's chips in place; prepending again would show one
    mention twice."""
    src = open("web/sidecar/app.js").read()
    body = src[src.index("function addAlert("):src.index("function positionAlert(")]
    assert "const existing = findAlertRow(" in body
    # The lookup has to happen before the insert, and the insert has to be
    # conditional on it. (Matched on the statements, not the bare words:
    # the comment above the lookup uses "prepend" too.)
    assert body.index("const existing = findAlertRow(") < body.index("alertsEl.prepend(")
    assert "if (!existing) alertsEl.prepend(row);" in body
