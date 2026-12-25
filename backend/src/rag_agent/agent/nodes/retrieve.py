"""Standard 检索链：dense / sparse / fusion / rerank / evaluate。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.evidence_audit import audit_evidence, documents_mode, key_conditions
from rag_agent.agent.planning.types import FILTER_OVERSAMPLE, MAX_CANDIDATES, MAX_STANDARD_RETRIES
from rag_agent.agent.state import AgentState
from rag_agent.agent.tools.filters import apply_filters
from rag_agent.agent.tracing import degraded, traced
from rag_agent.model_gateway.exceptions import ModelGatewayError
from rag_agent.rag.retrieval.search import fuse_hits


def _filter_hits(hits: list[dict[str, Any]], filters: dict[str, Any]) -> list[dict[str, Any]]:
    return apply_filters(hits, filters.get("doc_ids") if filters else None)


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
        audit = update["evidence_audit"]
        return {
            "evidence_score": update["evidence_score"],
            "evidence_sufficient": update["evidence_sufficient"],
            "next_action": update["next_action"],
            "verdict": audit["verdict"],
            "covered": audit["covered"],
            "missing": audit["missing"],
            "conflicts": len(audit["conflicts"]),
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
        hits = state.get("reranked_results", [])
        query = str(_retrieval_config(state).get("query", "") or state.get("question", ""))
        need = state.get("need") or {}
        audit = audit_evidence(
            state.get("question", "") or query,
            hits,
            query=query,
            threshold=deps.settings.agent_evidence_threshold,
            conditions=key_conditions(need),
            attempts=state.get("retrieval_retry", 0) + 1,
            max_attempts=MAX_STANDARD_RETRIES + 1,
            underspecified=bool((need.get("signals") or {}).get("underspecified")),
            documents=documents_mode(need),
        )
        action = audit["next_action"]
        update: dict[str, Any] = {
            "evidence_score": audit["relevance"],
            "evidence_sufficient": audit["verdict"] in ("sufficient", "partial"),
            "evidence_audit": audit,
            "coverage_gaps": audit["gaps"],
            "partial": audit["verdict"] == "partial",
            "next_action": "continue",
        }
        if action == "retry":
            update["retrieval_retry"] = state.get("retrieval_retry", 0) + 1
            update["next_action"] = "retry_retrieval"
        elif action in ("refuse", "clarify"):
            update["fixed_reply"] = "no_evidence" if action == "refuse" else "clarify"
            update["next_action"] = action
        return update

    return evaluate_retrieval
