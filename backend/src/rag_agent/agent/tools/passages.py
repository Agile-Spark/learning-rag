"""条文检索：Adaptive / Agentic 复用与 Standard 相同的 Hybrid 服务。"""

from __future__ import annotations

import asyncio
from typing import Any

from rag_agent.agent.deps import AgentDeps, run_in_search_executor
from rag_agent.agent.planning.types import CANDIDATE_K, FILTER_OVERSAMPLE, FUSION_K, MAX_CANDIDATES
from rag_agent.agent.tools.filters import aallowed_doc_ids, allowed_doc_ids, apply_filters
from rag_agent.model_gateway.exceptions import ModelGatewayError
from rag_agent.rag.retrieval.search import fuse_hits


def _candidate_k(filters: list[str] | None) -> int:
    if filters is None:
        return CANDIDATE_K
    return min(CANDIDATE_K * FILTER_OVERSAMPLE, MAX_CANDIDATES)


def search_passages(
    deps: AgentDeps,
    query: str,
    *,
    top_k: int,
    category: str = "",
    doc_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    filters = allowed_doc_ids(deps, category=category, requested=doc_ids)
    candidate_k = _candidate_k(filters)
    dense = apply_filters(deps.search.dense(query, candidate_k), filters)
    sparse = apply_filters(deps.search.sparse(query, candidate_k), filters)
    fused = fuse_hits(dense, sparse, FUSION_K)
    if not fused or not deps.settings.agent_rerank or deps.reranker is None:
        return fused[:top_k]
    try:
        ranked = deps.reranker.rerank(
            query, [f"{hit['title']}\n{hit['text']}" for hit in fused], top_n=top_k
        )
    except ModelGatewayError:
        return fused[:top_k]
    return [{**fused[item.index], "rerank_score": item.score} for item in ranked]


async def asearch_passages(
    deps: AgentDeps,
    query: str,
    *,
    top_k: int,
    category: str = "",
    doc_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    filters = await aallowed_doc_ids(deps, category=category, requested=doc_ids)
    candidate_k = _candidate_k(filters)
    dense, sparse = await asyncio.gather(
        run_in_search_executor(deps, deps.search.dense, query, candidate_k),
        run_in_search_executor(deps, deps.search.sparse, query, candidate_k),
    )
    fused = fuse_hits(apply_filters(dense, filters), apply_filters(sparse, filters), FUSION_K)
    if not fused or not deps.settings.agent_rerank or deps.reranker is None:
        return fused[:top_k]
    try:
        ranked = await deps.reranker.arerank(
            query, [f"{hit['title']}\n{hit['text']}" for hit in fused], top_n=top_k
        )
    except ModelGatewayError:
        return fused[:top_k]
    return [{**fused[item.index], "rerank_score": item.score} for item in ranked]
