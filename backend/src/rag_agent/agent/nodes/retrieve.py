"""检索：dense_retrieval、sparse_retrieval、fusion、rerank、evaluate_retrieval。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.nodes.understand import FILTER_OVERSAMPLE, MAX_CANDIDATES
from rag_agent.agent.state import AgentState
from rag_agent.agent.tracing import degraded, traced
from rag_agent.model_gateway.exceptions import ModelGatewayError
from rag_agent.rag.retrieval.search import fuse_hits

MAX_RETRIEVAL_RETRIES = 1


def _filter_hits(hits: list[dict[str, Any]], filters: dict[str, Any]) -> list[dict[str, Any]]:
    doc_ids = filters.get("doc_ids")
    if doc_ids is None:
        return hits
    allowed = set(doc_ids)
    return [hit for hit in hits if hit["doc_id"] in allowed]


def _retrieval_config(state: AgentState) -> dict[str, Any]:
    return state.get("retrieval_config") or {}


def _candidate_k(state: AgentState) -> int:
    k = int(_retrieval_config(state).get("candidate_k", 0))
    if state.get("filters"):
        k = min(k * FILTER_OVERSAMPLE, MAX_CANDIDATES)
    return k


def _top(hits: list[dict[str, Any]], key: str) -> float | None:
    return round(float(hits[0][key]), 4) if hits else None


def _retrieval_input(state: AgentState) -> dict[str, Any]:
    return {
        "query": _retrieval_config(state).get("query", ""),
        "candidate_k": _candidate_k(state),
        "filtered": bool(state.get("filters")),
    }


def make_dense_retrieval(deps: AgentDeps):
    @traced(
        "dense_retrieval",
        lambda u: {
            "hits": len(u["vector_results"]),
            "top_score": _top(u["vector_results"], "vector_score"),
        },
        inputs=_retrieval_input,
    )
    def dense_retrieval(state: AgentState) -> dict[str, Any]:
        hits = deps.search.dense(_retrieval_config(state).get("query", ""), _candidate_k(state))
        return {"vector_results": _filter_hits(hits, state.get("filters", {}))}

    return dense_retrieval


def make_sparse_retrieval(deps: AgentDeps):
    @traced(
        "sparse_retrieval",
        lambda u: {
            "hits": len(u["keyword_results"]),
            "top_score": _top(u["keyword_results"], "bm25_score"),
        },
        inputs=_retrieval_input,
    )
    def sparse_retrieval(state: AgentState) -> dict[str, Any]:
        hits = deps.search.sparse(_retrieval_config(state).get("query", ""), _candidate_k(state))
        return {"keyword_results": _filter_hits(hits, state.get("filters", {}))}

    return sparse_retrieval


@traced(
    "fusion",
    lambda u: {"fused": len(u["fused_results"])},
    inputs=lambda s: {
        "vector_hits": len(s.get("vector_results", [])),
        "keyword_hits": len(s.get("keyword_results", [])),
        "fusion_k": _retrieval_config(s).get("fusion_k", 0),
    },
)
def fusion(state: AgentState) -> dict[str, Any]:
    fused = fuse_hits(
        state.get("vector_results", []),
        state.get("keyword_results", []),
        _retrieval_config(state).get("fusion_k", 0),
    )
    return {"fused_results": fused}


def make_rerank(deps: AgentDeps):
    @traced(
        "rerank",
        lambda u: {
            "results": len(u["reranked_results"]),
            "reranked": any("rerank_score" in h for h in u["reranked_results"]),
        },
        inputs=lambda s: {
            "query": _retrieval_config(s).get("query", ""),
            "candidates": len(s.get("fused_results", [])),
            "top_k": _retrieval_config(s).get("top_k", 0),
            "rerank": _retrieval_config(s).get("rerank", False),
        },
    )
    def rerank(state: AgentState) -> dict[str, Any]:
        config = _retrieval_config(state)
        fused = state.get("fused_results", [])
        top_k = int(config.get("top_k", 0))
        passthrough = {"reranked_results": fused[:top_k]}
        if not fused or not config.get("rerank") or deps.reranker is None:
            return passthrough
        try:
            hits = deps.reranker.rerank(
                str(config.get("query", "")),
                [f"{h['title']}\n{h['text']}" for h in fused],
                top_n=top_k,
            )
        except ModelGatewayError as exc:
            return degraded(passthrough, f"重排失败，沿用融合顺序：{exc}")
        return {
            "reranked_results": [{**fused[h.index], "rerank_score": h.score} for h in hits],
        }

    return rerank


def make_evaluate_retrieval(deps: AgentDeps):
    def summarize(update: dict[str, Any]) -> dict[str, Any]:
        return {
            "evidence_score": update["evidence_score"],
            "evidence_sufficient": update["evidence_sufficient"],
            "next_action": update["next_action"],
        }

    @traced(
        "evaluate_retrieval",
        summarize,
        inputs=lambda s: {
            "hits": len(s.get("reranked_results", [])),
            "threshold": deps.settings.agent_evidence_threshold,
            "retry": s.get("retrieval_retry", 0),
        },
    )
    def evaluate_retrieval(state: AgentState) -> dict[str, Any]:
        """证据分数 = 进入上下文的块里最高的向量余弦相似度（重排只改顺序，不改变这个口径）。

        只有 BM25 命中的块没有向量分数，按 0 计：关键词碰巧撞上不算语义上的依据。
        """
        hits = state.get("reranked_results", [])
        score = max((float(h.get("vector_score") or 0.0) for h in hits), default=0.0)
        sufficient = bool(hits) and score >= deps.settings.agent_evidence_threshold
        retry = state.get("retrieval_retry", 0)
        # 改写后的查询可能跑偏：证据不足时换回原问题、放宽数量再试一次
        can_retry = (
            not sufficient
            and retry < MAX_RETRIEVAL_RETRIES
            and state.get("rewritten_query", "") != state.get("question", "")
        )
        update: dict[str, Any] = {
            "evidence_score": round(score, 4),
            "evidence_sufficient": sufficient,
            "next_action": "retry_retrieval" if can_retry else "continue",
        }
        if can_retry:
            update["retrieval_retry"] = retry + 1
        return update

    return evaluate_retrieval
