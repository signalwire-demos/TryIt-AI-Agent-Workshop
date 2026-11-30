"""Every "View Python source" link must land on a file that is published.

This repo is private, so the workshop page links to a read-only copy of the
step agents under tryit/ in the public signalwire-demos/workshop repo.
scripts/export_workshop_source.sh is what puts them there. A step the page
links but the script does not copy is a dead link for every attendee.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEMPLATE = (ROOT / "templates" / "workshop.html").read_text()
SCRIPT = (ROOT / "scripts" / "export_workshop_source.sh").read_text()
STAGING_META = (ROOT / "experiences" / "workshop_staging" / "steps_meta.py").read_text()

EXPORTED = set(re.findall(r"^\s+(experiences/\S+\.py)\s*$", SCRIPT, re.M))


def test_links_point_at_the_public_copy():
    assert 'const REPO = "signalwire-demos/workshop";' in TEMPLATE
    assert "/tryit/experiences/" in TEMPLATE


def test_every_main_workshop_step_is_exported():
    stems = set(re.findall(r'stem:\s*"(\w+)"', TEMPLATE))
    assert stems, "no step stems found in workshop.html"
    for stem in stems:
        assert f"experiences/workshop_steps/{stem}.py" in EXPORTED, stem


def test_every_staging_version_is_exported():
    files = set(re.findall(r'"file":\s*"(\w+\.py)"', STAGING_META))
    assert files, "no staging files found in steps_meta.py"
    for f in files:
        assert f"experiences/workshop_staging/{f}" in EXPORTED, f


def test_every_exported_file_exists():
    assert len(EXPORTED) == 12
    for f in EXPORTED:
        assert (ROOT / f).is_file(), f
