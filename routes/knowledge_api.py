"""The "Ask SignalWire" knowledge base over HTTP, for the staging workshop.

Speaks the remote-search protocol of the SDK's native_vector_search skill
(GET /health, POST /search -> {"results": [{content, score, metadata}]}), so
an attendee's own agent can use the same knowledge with one line:

    self.add_skill("native_vector_search", {
        "remote_url": "https://tryit.signalwire.com/staging/knowledge",
        "index_name": "signalwire"})

The hybrid staging agents use Sigmond's search server instead (experiences/
workshop_staging/knowledge.py); this endpoint stays public for attendees.
"""
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from knowledge import default_kb
from knowledge.search import HERE
from ratelimit import client_ip, limiters

router = APIRouter(prefix="/staging/knowledge")

MAX_COUNT = 8
MAX_QUERY = 300


def _sources() -> dict:
    try:
        return json.loads((HERE / "sources.json").read_text())
    except Exception:
        return {}


@router.get("/health")
def health():
    src = _sources()
    return {"status": "ok", "index_name": "signalwire",
            "docs_sha": src.get("docs_sha"), "built_at": src.get("built_at"),
            "documents": len(default_kb().docs)}


@router.post("/search")
async def search(request: Request):
    lim = limiters(request)
    ip = client_ip(request)
    if not lim["knowledge_ip"].check(ip):
        return JSONResponse(status_code=429, content={"detail": "rate limited"})
    lim["knowledge_ip"].hit(ip)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("query"), str):
        return JSONResponse(status_code=400, content={"detail": "query is required"})
    query = body["query"].strip()[:MAX_QUERY]
    try:
        count = max(1, min(int(body.get("count") or 3), MAX_COUNT))
    except (TypeError, ValueError):
        count = 3
    hits = default_kb().search(query, count) if query else []
    return {"query": query, "results": [
        {"content": h["text"], "score": h["score"],
         # filename and section are the keys native_vector_search reads to
         # cite a result; the page URL is the citation that helps a caller.
         "metadata": {"filename": h["url"],
                      "section": h["title"] + (f" - {h['heading']}" if h["heading"] else ""),
                      "title": h["title"], "url": h["url"], "source": h["section"],
                      "coverage": h["coverage"]}}
        for h in hits]}
