"""Every third-party script the site loads is pinned and integrity-checked.

An unversioned or major-only CDN URL (`@signalwire/client`, `mermaid@11`)
changes what visitors run whenever the CDN does, on pages that handle
connected-space credentials. So each external <script src> must name an exact
version and carry `integrity` + `crossorigin`, and the runtime SDK loaders
must set both too. scripts/cdn_drift.py reports when a pin falls behind npm.

To upgrade one: change the version, then recompute its hash from the final URL
(after redirects) and paste it in:

    curl -sSL <url> | openssl dgst -sha384 -binary | openssl base64 -A
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HTML = sorted([*ROOT.glob("templates/*.html"), *ROOT.glob("web/**/*.html")])
LOADERS = [ROOT / "web/call-widget.js", ROOT / "web/help-call.js"]

_EXTERNAL_SCRIPT = re.compile(r"<script\b[^>]*\bsrc=\"(https?://[^\"]+)\"[^>]*>", re.I)
_EXACT = re.compile(r"@\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?/")
_SRI = re.compile(r'integrity="sha384-[A-Za-z0-9+/=]{64}"')


def _external_scripts():
    for path in HTML:
        for m in _EXTERNAL_SCRIPT.finditer(path.read_text()):
            yield path.relative_to(ROOT), m.group(0), m.group(1)


def test_there_are_external_scripts_to_check():
    assert sum(1 for _ in _external_scripts()) >= 10


@pytest.mark.parametrize("rel,tag,url", list(_external_scripts()),
                         ids=lambda v: str(v)[:60])
def test_external_script_is_pinned_and_integrity_checked(rel, tag, url):
    assert _EXACT.search(url), f"{rel}: {url} must name an exact version"
    assert _SRI.search(tag), f"{rel}: {url} has no sha384 integrity attribute"
    assert 'crossorigin="anonymous"' in tag, f"{rel}: {url} needs crossorigin"


@pytest.mark.parametrize("path", LOADERS, ids=lambda p: p.name)
def test_runtime_sdk_loader_sets_integrity(path):
    js = path.read_text()
    assert re.search(r'SDK_URL = "https://[^"]*@\d+\.\d+\.\d+[^"]*/[^"]+"', js)
    assert re.search(r'SDK_SRI = "sha384-[A-Za-z0-9+/=]{64}"', js)
    assert "s.integrity = SDK_SRI" in js and 's.crossOrigin = "anonymous"' in js


def test_workshop_inline_loader_sets_integrity():
    html = (ROOT / "templates/workshop.html").read_text()
    assert re.search(r's\.integrity = "sha384-[A-Za-z0-9+/=]{64}"', html)
    assert 's.crossOrigin = "anonymous"' in html


def test_cdn_drift_finds_every_pin():
    import importlib.util
    spec = importlib.util.spec_from_file_location("cdn_drift", ROOT / "scripts/cdn_drift.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    pins = mod.find_pins(ROOT)
    assert {"@signalwire/js", "mermaid", "chart.js"} <= set(pins)
    reports = mod.check(pins, lookup=lambda pkg: ("999.0.0", "2099-01-01"))
    assert all(r["status"] == "behind" for r in reports)
    reports = mod.check(pins, lookup=lambda pkg: (max(pins[pkg]["versions"], key=mod._key), ""))
    assert all(r["status"] == "current" for r in reports)


def _load_drift():
    import importlib.util
    spec = importlib.util.spec_from_file_location("cdn_drift", ROOT / "scripts/cdn_drift.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_update_moves_every_page_and_the_record_together(tmp_path):
    """--update rewrites version and hash everywhere, resets live_verified,
    and never fetches anything (the downloader is injected)."""
    import json
    mod = _load_drift()
    old = "https://cdn.signalwire.com/@signalwire/js@4.0.0-rc.5/dist/browser.umd.js"
    new = old.replace("rc.5", "rc.9")
    hashes = {old: "sha384-" + "A" * 64, new: "sha384-" + "B" * 64}
    (tmp_path / "templates").mkdir()
    (tmp_path / "web" / "apps" / "x").mkdir(parents=True)
    page = f'<script src="{old}" integrity="{hashes[old]}" crossorigin="anonymous"></script>'
    (tmp_path / "templates" / "a.html").write_text(page)
    (tmp_path / "web" / "apps" / "x" / "index.html").write_text(page)
    (tmp_path / "web" / "loader.js").write_text(f'var SDK_URL = "{old}";\nvar SDK_SRI = "{hashes[old]}";\n')
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "browser_sdk.json").write_text(json.dumps(
        {"package": "@signalwire/js", "version": "4.0.0-rc.5", "url": old,
         "integrity": hashes[old], "live_verified": "2026-12-11"}))

    reports = mod.check(mod.find_pins(tmp_path), lookup=lambda pkg: ("4.0.0-rc.9", ""))
    moved = mod.update(reports, root=tmp_path, fetch_sri=lambda u: hashes[u])

    assert len(moved) == 1 and moved[0]["to"] == "4.0.0-rc.9" and not moved[0]["major"]
    for f in ("templates/a.html", "web/apps/x/index.html", "web/loader.js"):
        text = (tmp_path / f).read_text()
        assert new in text and hashes[new] in text and old not in text and hashes[old] not in text
    rec = json.loads((tmp_path / "docs" / "browser_sdk.json").read_text())
    assert rec["version"] == "4.0.0-rc.9" and rec["url"] == new
    assert rec["integrity"] == hashes[new] and rec["live_verified"] is None


def test_update_leaves_a_package_alone_when_the_new_file_cannot_be_fetched(tmp_path):
    mod = _load_drift()
    old = "https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js"
    (tmp_path / "templates").mkdir()
    (tmp_path / "web").mkdir()
    page = f'<script src="{old}" integrity="sha384-{"C" * 64}" crossorigin="anonymous"></script>'
    (tmp_path / "templates" / "w.html").write_text(page)

    def fetch(url):
        if "12.4.1" in url:
            raise OSError("404")
        return "sha384-" + "C" * 64

    reports = mod.check(mod.find_pins(tmp_path), lookup=lambda pkg: ("12.4.1", ""))
    moved = mod.update(reports, root=tmp_path, fetch_sri=fetch)
    assert moved and "error" in moved[0]
    assert (tmp_path / "templates" / "w.html").read_text() == page
