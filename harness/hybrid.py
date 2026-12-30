"""Hybrid search (v0.20.11 Phase C): BM25 + embeddings + rerank.

Local-first, no paid API required. BM25 always runs over the live
documents. Embeddings join only when an embedding model is
configured (BELAY_EMBED_MODEL, served by the local Ollama endpoint
by default); with no model, or when the model errors, search
degrades to BM25 alone and says so in `mode_used` -- it never
pretends a semantic layer ran when none did.

Fusion is reciprocal-rank (RRF) with BM25 weighted above the
embedding rank, per the squad trap: over-weighted embeddings
surface irrelevant matches, so lexical evidence leads and the
vector rank only reorders near-ties and adds semantic recall.
A deterministic rerank then boosts exact-phrase and title-field
matches. `compare_baseline` runs BM25-only beside hybrid on the
same corpus so the gain (or lack of it) is measured, not claimed.
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.request
from collections import Counter

_TOKEN_RE = re.compile(r"[a-z0-9]+")
# BM25 leads; embeddings assist. Pinned by test.
BM25_WEIGHT = 2.0
EMBED_WEIGHT = 1.0
_RRF_K = 60


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(str(text or "").lower())


def bm25_scores(query: str, docs: list[dict]) -> list[float]:
    """BM25 (k1=1.5, b=0.75) per doc. Docs: {title, body}."""
    q_terms = tokenize(query)
    if not q_terms or not docs:
        return [0.0] * len(docs)
    doc_tokens = [
        tokenize(d.get("title", "")) * 2 + tokenize(d.get("body", ""))
        for d in docs
    ]
    n = len(docs)
    avg_len = sum(len(t) for t in doc_tokens) / n or 1.0
    df = Counter()
    for toks in doc_tokens:
        df.update(set(toks))
    scores = []
    for toks in doc_tokens:
        tf = Counter(toks)
        length = len(toks) or 1
        score = 0.0
        for term in q_terms:
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            freq = tf[term]
            score += idf * freq * 2.5 / (
                freq + 1.5 * (0.25 + 0.75 * length / avg_len)
            )
        scores.append(score)
    return scores


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class OllamaEmbedder:
    """Embeddings from a local Ollama model. No key, no cloud."""

    def __init__(self, model: str, base_url: str = "http://localhost:11434",
                 timeout: float = 10.0, opener=None):
        self.model = model
        self.base_url = base_url.rstrip("/").removesuffix("/v1")
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            req = urllib.request.Request(
                self.base_url + "/api/embeddings",
                data=json.dumps(
                    {"model": self.model, "prompt": text[:4000]}
                ).encode(),
                headers={"Content-Type": "application/json"},
            )
            with self._opener(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode())
            vec = payload.get("embedding") or []
            if not vec:
                raise ValueError("embedding model returned no vector")
            out.append([float(v) for v in vec])
        return out


def embedder_from_env(base_url: str | None = None):
    """The configured embedder, or None (BM25-only degrade)."""
    model = os.environ.get("BELAY_EMBED_MODEL", "").strip()
    if not model:
        return None
    base = (
        base_url
        or os.environ.get("HARNESS_LLM_BASE_URL", "http://localhost:11434")
    )
    return OllamaEmbedder(model, base)


def _ranks(scores: list[float]) -> dict[int, int]:
    order = sorted(range(len(scores)), key=lambda i: -scores[i])
    return {idx: rank + 1 for rank, idx in enumerate(order)
            if scores[idx] > 0}


def hybrid_search(query: str, docs: list[dict], embedder=None,
                  limit: int = 25) -> dict:
    """Rank docs for query. Returns {mode_used, results:[{index,
    score, bm25, embed}]}. mode_used is "hybrid", "bm25" (no
    model configured), or "bm25-degraded" (model errored)."""
    bm25 = bm25_scores(query, docs)
    embed_scores = [0.0] * len(docs)
    mode = "bm25"
    if embedder is not None and docs:
        try:
            texts = [query] + [
                (d.get("title", "") + "\n" + d.get("body", ""))[:4000]
                for d in docs
            ]
            vectors = embedder.embed(texts)
            embed_scores = [
                max(0.0, _cosine(vectors[0], v)) for v in vectors[1:]
            ]
            mode = "hybrid"
        except Exception:  # noqa: BLE001 - degrade, never fail search
            mode = "bm25-degraded"
            embed_scores = [0.0] * len(docs)
    bm25_rank = _ranks(bm25)
    embed_rank = _ranks(embed_scores)
    phrase = " ".join(tokenize(query))
    results = []
    for i, doc in enumerate(docs):
        if i not in bm25_rank and i not in embed_rank:
            continue
        score = 0.0
        if i in bm25_rank:
            score += BM25_WEIGHT / (_RRF_K + bm25_rank[i])
        if i in embed_rank:
            score += EMBED_WEIGHT / (_RRF_K + embed_rank[i])
        # Deterministic rerank: exact phrase, then title terms.
        body_norm = " ".join(tokenize(doc.get("body", "")))
        title_norm = " ".join(tokenize(doc.get("title", "")))
        if phrase and phrase in body_norm:
            score *= 1.25
        if phrase and phrase in title_norm:
            score *= 1.5
        results.append({
            "index": i, "score": round(score, 6),
            "bm25": round(bm25[i], 4),
            "embed": round(embed_scores[i], 4),
        })
    results.sort(key=lambda r: -r["score"])
    return {"mode_used": mode, "results": results[:limit]}


def compare_baseline(query: str, docs: list[dict], embedder=None,
                     limit: int = 10) -> dict:
    """BM25-only beside hybrid, same corpus: the measured delta."""
    base = hybrid_search(query, docs, embedder=None, limit=limit)
    hybrid = hybrid_search(query, docs, embedder=embedder, limit=limit)
    return {
        "query": query,
        "bm25_only": [r["index"] for r in base["results"]],
        "hybrid": [r["index"] for r in hybrid["results"]],
        "mode_used": hybrid["mode_used"],
        "added_by_hybrid": [
            i for i in (r["index"] for r in hybrid["results"])
            if i not in {r["index"] for r in base["results"]}
        ],
    }
