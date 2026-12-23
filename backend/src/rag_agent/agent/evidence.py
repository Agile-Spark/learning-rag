"""检索证据打分：Rerank 优先，否则向量分与高置信 BM25 取或。"""

from __future__ import annotations

from typing import Any

BM25_RANK_LIMIT = 3


def _query_overlap(query: str, hit: dict[str, Any]) -> bool:
    text = f"{hit.get('title', '')}{hit.get('text', '')}"
    grams = {query[i : i + 2] for i in range(max(len(query) - 1, 0)) if query[i : i + 2].strip()}
    return any(gram in text for gram in grams) if grams else bool(query and query in text)


def score_hits(hits: list[dict[str, Any]], *, query: str, threshold: float) -> tuple[float, bool]:
    if not hits:
        return 0.0, False
    rerank_scores = [float(h["rerank_score"]) for h in hits if h.get("rerank_score") is not None]
    if rerank_scores:
        score = max(rerank_scores)
        return round(score, 4), score >= threshold
    vector_best = max((float(h.get("vector_score") or 0.0) for h in hits), default=0.0)
    sparse_ok = any(
        h.get("bm25_score") is not None
        and int(h.get("bm25_rank") or 99) <= BM25_RANK_LIMIT
        and _query_overlap(query, h)
        for h in hits
    )
    score = vector_best if vector_best else (threshold if sparse_ok else 0.0)
    return round(score, 4), bool(hits) and (vector_best >= threshold or sparse_ok)
