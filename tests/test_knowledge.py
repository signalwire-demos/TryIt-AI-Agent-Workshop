"""The "Ask SignalWire" knowledge base: corpus, FAQ, search quality, HTTP API.

The staging workshop's guide answers from this, so a bad rebuild (MDX
leaking into answers, broken links, a ranking regression) must fail here
rather than on a live call.
"""
import gzip
import json
import re

import pytest

from knowledge import default_kb, faq_kb
from knowledge.search import DOCS_FILE, FAQ_FILE, HERE, KnowledgeBase, tokenize


def _docs():
    with gzip.open(DOCS_FILE, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


# -- the corpus ----------------------------------------------------------------

def test_corpus_is_pinned_to_a_docs_commit():
    src = json.loads((HERE / "sources.json").read_text())
    assert src["docs_repo"] == "https://github.com/signalwire/docs"
    assert re.fullmatch(r"[0-9a-f]{40}", src["docs_sha"])
    assert src["chunks"] == len(_docs()) > 1500


def test_every_chunk_links_to_the_public_docs():
    for d in _docs():
        assert d["url"].startswith("https://signalwire.com/docs"), d["id"]
        assert "//" not in d["url"].removeprefix("https://"), d["url"]
        assert d["title"] and d["text"], d["id"]


def test_no_mdx_or_site_widgets_leak_into_answers():
    for d in _docs():
        for junk in ("<ParamField", "<Card", "<llms-", "</", "@/components", "```mermaid"):
            assert junk not in d["text"], (d["id"], junk)


def test_chunks_are_answer_sized():
    sizes = [len(d["text"].split()) for d in _docs()]
    assert max(sizes) <= 320
    assert sum(s < 25 for s in sizes) / len(sizes) < 0.1


# -- the FAQ -------------------------------------------------------------------

def test_faq_entries_are_complete_and_sourced():
    entries = json.loads(FAQ_FILE.read_text())
    ids = [e["id"] for e in entries]
    assert len(ids) == len(set(ids))
    for e in entries:
        assert e["status"] in ("draft", "reviewed", "needs_review"), e["id"]
        assert e["source_url"].startswith("https://signalwire.com/"), e["id"]
        assert e["questions"] and len(e["answer"].split()) >= 20, e["id"]
        # Spoken on a call: no markdown, no raw URLs in the answer itself.
        assert "*" not in e["answer"] and "http" not in e["answer"], e["id"]


def test_pricing_is_never_quoted():
    pricing = next(e for e in json.loads(FAQ_FILE.read_text()) if e["id"] == "pricing")
    assert not re.search(r"\$\s*\d|\d+\s*(cents?|dollars?) per", pricing["answer"])


def test_faq_only_index_has_no_docs():
    assert {d["section"] for d in faq_kb().docs} == {"FAQ"}


# -- search --------------------------------------------------------------------

def test_tokenize_splits_identifiers_and_drops_stopwords():
    toks = tokenize("What is gather_info for?")
    assert "gather_info" in toks and "gather" in toks and "info" in toks
    assert "what" not in toks and "is" not in toks


def test_search_prefers_reviewed_answers():
    top = default_kb().search("What is SWAIG?", 3)[0]
    assert top["section"] == "FAQ" and top["coverage"] == 1.0


def test_one_hit_per_page():
    hits = default_kb().search("DataMap webhook output", 5)
    pages = [h["id"].split("#")[0] for h in hits]
    assert len(pages) == len(set(pages))


def test_empty_and_stopword_queries_return_nothing():
    kb = default_kb()
    assert kb.search("", 3) == [] and kb.search("what is the", 3) == []


def test_retrieval_eval_holds():
    """scripts/eval_knowledge.py on knowledge/eval_questions.json. Raise these
    as the corpus improves; never lower them to make a change pass."""
    from scripts.eval_knowledge import evaluate
    r = evaluate()
    assert r["answerable"] >= 40
    assert r["hit_at_3"] >= 0.95, r["misses"]
    assert r["hit_at_1"] >= 0.8, r["misses"]
    assert r["off_topic_rejected"] == 1.0, r["off_topic_leaks"]


def test_in_memory_base_works_without_files():
    kb = KnowledgeBase([{"id": "a#0", "title": "Hello", "heading": "", "section": "X",
                         "url": "https://signalwire.com/docs/x", "text": "greeting words"}])
    assert kb.search("hello", 1)[0]["coverage"] == 1.0


# -- HTTP: the remote-search protocol of native_vector_search -------------------

def test_health(client):
    r = client.get("/staging/knowledge/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["documents"] > 1500 and len(body["docs_sha"]) == 40


def test_search_speaks_the_native_vector_search_protocol(client):
    r = client.post("/staging/knowledge/search",
                    json={"query": "How do I transfer a call?", "index_name": "signalwire",
                          "count": 3, "similarity_threshold": 0.0, "tags": []})
    assert r.status_code == 200
    results = r.json()["results"]
    assert 1 <= len(results) <= 3
    for res in results:
        # The keys the SDK's _search_remote and its formatter read.
        assert set(res) == {"content", "score", "metadata"}
        assert res["metadata"]["filename"].startswith("https://signalwire.com/")
        assert "section" in res["metadata"]


def test_search_validates_and_clamps(client):
    assert client.post("/staging/knowledge/search", json={}).status_code == 400
    assert client.post("/staging/knowledge/search", content=b"not json",
                       headers={"content-type": "application/json"}).status_code == 400
    r = client.post("/staging/knowledge/search", json={"query": "SWML", "count": 500})
    assert len(r.json()["results"]) <= 8


def test_search_is_rate_limited(client, monkeypatch):
    import ratelimit
    monkeypatch.setattr(ratelimit, "KNOWLEDGE_IP_LIMIT", 2)
    client.app.state.__dict__.pop("rate_limiters", None)
    codes = [client.post("/staging/knowledge/search", json={"query": "SWML"}).status_code
             for _ in range(3)]
    assert codes == [200, 200, 429]
