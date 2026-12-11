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
    assert {"@signalwire/client", "@signalwire/js", "mermaid", "chart.js"} <= set(pins)
    reports = mod.check(pins, lookup=lambda pkg: ("999.0.0", "2099-01-01"))
    assert all(r["status"] == "behind" for r in reports)
    reports = mod.check(pins, lookup=lambda pkg: (max(pins[pkg]["versions"], key=mod._key), ""))
    assert all(r["status"] == "current" for r in reports)
