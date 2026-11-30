"""BM25 search over the SignalWire docs corpus and the curated FAQ.

Why BM25 and not embeddings: the questions are full of exact product terms
(SWML, SWAIG, DataMap, gather_info, LaML) that keyword ranking matches
precisely, it needs no model download on the server, and it gives the same
answer every time, which is what the retrieval eval in tests needs.
"""
from __future__ import annotations

import gzip
import json
import math
import re
import threading
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCS_FILE = HERE / "signalwire_docs.jsonl.gz"
FAQ_FILE = HERE / "faq.json"

_STOP = set("""a an and are as at be by can could do does for from had has have how i if in
into is it its me my of on or our please should so tell that the their them then there
these this to us was we what when where which who why will with would you your about
any some just like want need know signalwire's""".split())

# Spoken and informal ways of saying the platform's terms.
_SYNONYMS = {
    "swaig": ["function", "tool"],
    "tool": ["swaig", "function"],
    "tools": ["swaig", "function"],
    "twilio": ["compatibility", "laml", "cxml"],
    "migrate": ["compatibility", "migration"],
    "price": ["pricing", "cost", "billing"],
    "pricing": ["price", "cost", "billing"],
    "cost": ["pricing", "billing"],
    "rag": ["search", "knowledge", "datasphere"],
    "knowledge": ["datasphere", "search"],
    "transfer": ["connect", "transfer"],
    "sms": ["message", "messaging"],
    "text": ["sms", "message"],
    "number": ["phone", "numbers"],
    "llm": ["model", "ai"],
    "voices": ["tts", "voice"],
    "voice": ["tts"],
    "speech": ["asr", "stt", "tts"],
    "hallucinate": ["prompt engineering", "best practices", "contexts"],
    "hallucinating": ["prompt engineering", "best practices", "contexts"],
    "see": ["vision", "visual"],
    "camera": ["vision", "visual"],
    "buy": ["purchase"],
    "human": ["transfer", "connect"],
    "person": ["transfer", "connect"],
}


def _stem(w: str) -> str:
    for suf in ("ing", "ies", "es", "s", "ed"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9_]+", (text or "").lower())
    out = []
    for w in words:
        if w in _STOP or len(w) < 2:
            continue
        out.append(_stem(w))
        if "_" in w:                       # gather_info -> gather, info as well
            out.extend(_stem(p) for p in w.split("_") if len(p) > 1 and p not in _STOP)
    return out


class KnowledgeBase:
    K1, B = 1.4, 0.72

    def __init__(self, docs: list[dict]):
        self.docs = docs
        self._tf: list[Counter] = []
        self._len: list[int] = []
        df: Counter = Counter()
        self._postings: dict[str, list[int]] = defaultdict(list)
        for i, d in enumerate(docs):
            # Title and heading count twice: a page titled "DataMap" is about it.
            toks = (tokenize(d.get("title", "")) * 2 + tokenize(d.get("heading", "")) * 2
                    + tokenize(d.get("description", "")) + tokenize(d.get("text", "")))
            if d.get("section") == "FAQ":
                toks += tokenize(" ".join(d.get("questions", []))) * 2
            tf = Counter(toks)
            self._tf.append(tf)
            self._len.append(len(toks))
            for t in tf:
                df[t] += 1
                self._postings[t].append(i)
        n = max(len(docs), 1)
        self._avg = sum(self._len) / n if docs else 1.0
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    @classmethod
    def load(cls, docs_file: Path = DOCS_FILE, faq_file: Path = FAQ_FILE) -> "KnowledgeBase":
        docs: list[dict] = []
        if faq_file.exists():
            for e in json.loads(faq_file.read_text(encoding="utf-8")):
                docs.append({"id": f"faq:{e['id']}", "title": e["title"], "heading": "",
                             "section": "FAQ", "url": e["source_url"], "description": "",
                             "text": e["answer"], "questions": e.get("questions", [])})
        if docs_file.exists():
            with gzip.open(docs_file, "rt", encoding="utf-8") as f:
                docs.extend(json.loads(line) for line in f if line.strip())
        return cls(docs)

    def _expand(self, query: str) -> dict[str, float]:
        """Query terms, plus weaker synonyms looked up by the spoken word."""
        weights: dict[str, float] = {}
        for word in re.findall(r"[a-z0-9_]+", (query or "").lower()):
            for t in tokenize(word):
                weights[t] = max(weights.get(t, 0), 1.0)
            for syn in _SYNONYMS.get(word, []):
                for st in tokenize(syn):
                    weights[st] = max(weights.get(st, 0), 0.4)
        return weights

    def _coverage(self, terms: dict[str, float], i: int) -> float:
        """Share of the question's meaningful words (idf-weighted) this chunk
        contains. Raw BM25 scores are not comparable across questions -- a
        question about SWML scores low because SWML is everywhere -- but "does
        the chunk contain what was asked about" is: an off-topic question
        ("banana bread") matches only its incidental words. Words the docs
        never use count against coverage at the corpus's highest idf."""
        max_idf = max(self._idf.values()) if self._idf else 1.0
        asked = [t for t, w in terms.items() if w >= 1.0]
        total = sum(self._idf.get(t, max_idf) for t in asked)
        if not total:
            return 0.0
        hit = sum(self._idf.get(t, max_idf) for t in asked if self._tf[i].get(t))
        return round(hit / total, 3)

    def search(self, query: str, count: int = 3) -> list[dict]:
        terms = self._expand(query)
        if not terms:
            return []
        scores: dict[int, float] = defaultdict(float)
        for t, w in terms.items():
            idf = self._idf.get(t)
            if idf is None:
                continue
            for i in self._postings[t]:
                f = self._tf[i][t]
                norm = f * (self.K1 + 1) / (f + self.K1 * (1 - self.B + self.B * self._len[i] / self._avg))
                scores[i] += w * idf * norm
        # Curated answers are reviewed by people; prefer them when they match.
        for i in scores:
            if self.docs[i].get("section") == "FAQ":
                scores[i] *= 1.5
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        out, seen_pages = [], set()
        for i, s in ranked:
            d = self.docs[i]
            # One hit per page: three chunks of the same page crowd out the rest.
            page = d["id"].split("#", 1)[0]
            if page in seen_pages:
                continue
            seen_pages.add(page)
            out.append({**{k: d.get(k, "") for k in ("id", "title", "heading", "section",
                                                    "url", "text")}, "score": round(s, 3),
                        "coverage": self._coverage(terms, i)})
            if len(out) >= count:
                break
        return out


_default: KnowledgeBase | None = None
_lock = threading.Lock()


def default_kb() -> KnowledgeBase:
    global _default
    if _default is None:
        with _lock:
            if _default is None:
                _default = KnowledgeBase.load()
    return _default


def search(query: str, count: int = 3) -> list[dict]:
    return default_kb().search(query, count)


_faq: KnowledgeBase | None = None


def faq_kb() -> KnowledgeBase:
    """The reviewed answers alone, without the docs."""
    global _faq
    if _faq is None:
        with _lock:
            if _faq is None:
                _faq = KnowledgeBase.load(docs_file=HERE / "no-docs", faq_file=FAQ_FILE)
    return _faq
