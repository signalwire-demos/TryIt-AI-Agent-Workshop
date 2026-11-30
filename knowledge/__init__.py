"""The "Ask SignalWire" knowledge base: public SignalWire docs plus a curated FAQ.

Built by scripts/build_knowledge.py (docs) and maintained by hand
(faq.json). search() is plain BM25 over both, in process, stdlib only: no
model download, nothing to host separately, deterministic enough to test.
"""
from .search import KnowledgeBase, default_kb, faq_kb, search  # noqa: F401
