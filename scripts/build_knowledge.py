#!/usr/bin/env python3
"""Build the "Ask SignalWire" knowledge base from SignalWire's public docs.

The staging workshop's guide agent answers questions about SignalWire from
this corpus, not from the model's memory. Every chunk comes from the public
docs repo (github.com/signalwire/docs, the source of signalwire.com/docs) and
carries the page's public URL, so an answer can always say where it came from.

    python scripts/build_knowledge.py                     # docs at upstream main
    python scripts/build_knowledge.py --ref <sha>         # a specific commit
    python scripts/build_knowledge.py --docs-dir ~/docs   # an existing checkout

Writes knowledge/signalwire_docs.jsonl.gz and records the docs commit, the
build time and per-section counts in knowledge/sources.json. Rebuild and
commit both to refresh the guide; tests/test_knowledge.py checks the result.
Stdlib only.
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "knowledge"
DOCS_REPO = "https://github.com/signalwire/docs"
SITE = "https://signalwire.com/docs"

# (directory under fern/products, public product slug, label). The Python SDK
# reference only: the TypeScript reference repeats the same concepts, and the
# workshop is Python. REST and RELAY references are per-endpoint stubs that
# drown the guides in search results, so the guides cover them instead.
SECTIONS = [
    ("home", "", "Overview"),
    ("platform", "platform", "Platform"),
    ("swml", "swml", "SWML"),
    ("call-flow-builder", "call-flow-builder", "Call Flow Builder"),
    ("compatibility-api", "compatibility-api", "Compatibility API"),
    ("server-sdks/pages/guides", "server-sdks", "Server SDK guides"),
    ("server-sdks/pages/reference/python/agents", "server-sdks", "Agents SDK reference"),
    ("server-sdks/pages/reference/python/core", "server-sdks", "Agents SDK reference"),
]

MAX_WORDS = 220
MIN_WORDS = 25


def sync_docs(ref: str | None, docs_dir: Path | None) -> tuple[Path, str]:
    if docs_dir:
        sha = subprocess.check_output(["git", "-C", str(docs_dir), "rev-parse", "HEAD"],
                                      text=True).strip()
        return docs_dir, sha
    tmp = Path(tempfile.mkdtemp(prefix="sw-docs-"))
    subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout",
                    DOCS_REPO, str(tmp)], check=True)
    subprocess.run(["git", "-C", str(tmp), "sparse-checkout", "set", "--no-cone",
                    *[f"fern/products/{d}/" for d, _, _ in SECTIONS]], check=True)
    subprocess.run(["git", "-C", str(tmp), "checkout", "-q", ref or "main"], check=True)
    sha = subprocess.check_output(["git", "-C", str(tmp), "rev-parse", "HEAD"], text=True).strip()
    return tmp, sha


# -- MDX to plain text ---------------------------------------------------------

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)


def frontmatter(text: str) -> tuple[dict, str]:
    m = _FRONTMATTER.match(text)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "-")):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, text[m.end():]


def _attr(tag: str, name: str) -> str:
    m = re.search(rf'{name}=["{{]"?([^"}}]+)"?[}}"]', tag)
    return m.group(1) if m else ""


def mdx_to_text(body: str) -> str:
    """Prose a search index and a spoken answer can use: no JSX, no imports."""
    # Code fences stay (they hold the exact method names people ask about),
    # trimmed so one long sample cannot fill a chunk.
    def code(m: re.Match) -> str:
        lines = m.group(2).strip().splitlines()[:12]
        return "\n```\n" + "\n".join(lines) + "\n```\n"
    body = re.sub(r"```(\w*)[^\n]*\n(.*?)```", code, body, flags=re.S)
    body = re.sub(r"^(import|export) .*$", "", body, flags=re.M)
    body = re.sub(r"\{/\*.*?\*/\}", "", body, flags=re.S)
    # Widgets meant for the site, not for text: drop them; keep llms-only text.
    body = re.sub(r"<llms-ignore\b[^>]*>.*?</llms-ignore>", "", body, flags=re.S)
    body = re.sub(r"</?llms-only\b[^>]*>", "", body)
    body = re.sub(r"```mermaid.*?```", "", body, flags=re.S)
    # Parameter docs: keep the parameter name and type as words.
    body = re.sub(r"<ParamField\b[^>]*>",
                  lambda m: f"\nParameter {_attr(m.group(0), 'path')} "
                            f"({_attr(m.group(0), 'type')}): ", body)
    body = re.sub(r"<Card\b[^>]*>",
                  lambda m: f"\n{_attr(m.group(0), 'title')}: ", body)
    body = re.sub(r"<(Tab|Accordion|Step)\b[^>]*>",
                  lambda m: f"\n{_attr(m.group(0), 'title')}\n", body)
    body = re.sub(r"</?[A-Z][A-Za-z]*\b[^>]*?/?>", "", body)    # other components
    # Raw HTML (lowercase tags) on landing pages. Code fences keep their
    # uppercase <YOUR_API_TOKEN> placeholders: those are not lowercase tags.
    body = re.sub(r"</?[a-z][a-z0-9-]*(\s[^<>]*)?/?>", "", body)
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", body)              # images
    body = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", body)          # links -> text
    body = re.sub(r"\[([^\]]+)\]\[[^\]]*\]", r"\1", body)        # [text][ref]
    body = re.sub(r"^\[[^\]]+\]:\s*\S+.*$", "", body, flags=re.M)  # ref definitions
    body = re.sub(r"`([^`\n]+)`", r"\1", body)                     # inline code
    body = re.sub(r"\*\*([^*]+)\*\*", r"\1", body)                 # bold
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body.strip()


def page_url(product_slug: str, meta: dict) -> str:
    """The page's public URL. A frontmatter slug is the path under its product
    (the docs link /docs/platform/addresses for slug: addresses); the few
    pages slugged plain "overview" sit under a nav section the frontmatter
    does not name, so the product root is the honest link for them."""
    slug = meta.get("slug", "").strip("/")
    base = f"{SITE}/{product_slug}".rstrip("/")
    if not slug or slug == "overview":
        return base
    return f"{base}/{slug}"


def chunks(title: str, text: str) -> list[tuple[str, str]]:
    """Split by headings, then by paragraphs, into chunks of at most MAX_WORDS."""
    out: list[tuple[str, str]] = []
    heading = ""
    buf: list[str] = []

    def flush():
        words = " ".join(buf).split()
        while words:
            piece, words = words[:MAX_WORDS], words[MAX_WORDS:]
            out.append((heading, " ".join(piece)))
        buf.clear()

    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        h = re.match(r"^#{1,4}\s+(.*)", para)
        if h:
            flush()
            heading = h.group(1).strip().strip("`")
            rest = para[h.end():].strip()
            if rest:
                buf.append(rest)
            continue
        if sum(len(p.split()) for p in buf) + len(para.split()) > MAX_WORDS:
            flush()
        buf.append(para)
    flush()
    # Reference pages are many short sections (Parameters, Returns, Example).
    # Pack neighbours together up to MAX_WORDS so a search hit carries enough
    # context to answer from, and no chunk is a lone fragment.
    merged: list[tuple[str, str]] = []
    for h, t in out:
        if merged:
            ph, pt = merged[-1]
            n = len(pt.split()) + len(t.split())
            if n <= MAX_WORDS or (len(t.split()) < MIN_WORDS and n <= MAX_WORDS + MIN_WORDS):
                label = ph if (h == ph or not h) else (f"{ph}; {h}" if ph else h)
                merged[-1] = (label, pt + (f" {h}: " if h and h != ph else " ") + t)
                continue
        merged.append((h, t))
    return merged


def build(docs: Path) -> tuple[list[dict], dict]:
    records: list[dict] = []
    counts: dict[str, int] = {}
    products = docs / "fern" / "products"
    for rel_dir, product_slug, label in SECTIONS:
        base = products / rel_dir
        for path in sorted(base.rglob("*.mdx")):
            meta, body = frontmatter(path.read_text(encoding="utf-8"))
            title = meta.get("title") or path.stem.replace("-", " ").title()
            if "changelog" in path.parts:
                # Changelog entries have no title; their first heading is it.
                h = re.search(r"^##\s+(.*)", body, re.M)
                title = f"Changelog {path.stem}: {h.group(1).strip()}" if h else title
            text = mdx_to_text(body)
            if len(text.split()) < MIN_WORDS:
                continue
            url = page_url(product_slug, meta)
            desc = meta.get("description", "")
            for i, (heading, chunk) in enumerate(chunks(title, text)):
                records.append({
                    "id": f"{path.relative_to(products).with_suffix('')}#{i}",
                    "title": title,
                    "heading": heading,
                    "section": label,
                    "url": url,
                    "description": desc if i == 0 else "",
                    "text": chunk,
                })
                counts[label] = counts.get(label, 0) + 1
    return records, counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ref", help="docs commit or branch (default: main)")
    ap.add_argument("--docs-dir", type=Path, help="use an existing checkout of signalwire/docs")
    args = ap.parse_args(argv)
    docs, sha = sync_docs(args.ref, args.docs_dir)
    records, counts = build(docs)
    OUT_DIR.mkdir(exist_ok=True)
    with gzip.open(OUT_DIR / "signalwire_docs.jsonl.gz", "wt", encoding="utf-8",
                   compresslevel=9) as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    sources = {
        "docs_repo": DOCS_REPO,
        "docs_sha": sha,
        "built_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "chunks": len(records),
        "sections": counts,
    }
    (OUT_DIR / "sources.json").write_text(json.dumps(sources, indent=2) + "\n")
    print(f"{len(records)} chunks from {DOCS_REPO}@{sha[:12]}: {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
