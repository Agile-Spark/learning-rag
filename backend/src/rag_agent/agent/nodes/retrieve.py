"""Standard 检索链：dense / sparse / fusion / rerank / evaluate。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.runtime import Runtime

from rag_agent.agent.deps import AgentDeps, run_in_search_executor
from rag_agent.agent.evidence_audit import audit_evidence, documents_mode, key_conditions
from rag_agent.agent.planning.types import FILTER_OVERSAMPLE, MAX_CANDIDATES, MAX_STANDARD_RETRIES
from rag_agent.agent.state import AgentState
from rag_agent.agent.tools.filters import apply_filters
from rag_agent.agent.tracing import degraded, traced
from rag_agent.model_gateway.exceptions import ModelGatewayError
from rag_agent.rag.retrieval.search import fuse_hits

# 两路检索在主图同一批并行执行，按图上的任务顺序标号，供 runtime 统一 node 事件与落库顺序。
_DENSE_ORDER = 0
_SPARSE_ORDER = 1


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


def _retrieval_input(order: int) -> Callable[[AgentState], dict[str, Any]]:
    def describe(state: AgentState) -> dict[str, Any]:
        return {
            "order": order,
            "query": _retrieval_config(state).get("query", ""),
            "candidate_k": _candidate_k(state),
            "filtered": bool(state.get("filters")),
        }

    return describe


@traced(
    "dense_retrieval",
    lambda u: {
        "hits": len(u["vector_results"]),
        "top_score": _top(u["vector_results"], "vector_score"),
    },
    inputs=_retrieval_input(_DENSE_ORDER),
)
async def dense_retrieval(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    hits = await run_in_search_executor(
        deps, deps.search.dense, _retrieval_config(state).get("query", ""), _candidate_k(state)
    )
    return {"vector_results": _filter_hits(hits, state.get("filters", {}))}


@traced(
    "sparse_retrieval",
    lambda u: {
        "hits": len(u["keyword_results"]),
        "top_score": _top(u["keyword_results"], "bm25_score"),
    },
    inputs=_retrieval_input(_SPARSE_ORDER),
)
async def sparse_retrieval(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    hits = await run_in_search_executor(
        deps, deps.search.sparse, _retrieval_config(state).get("query", ""), _candidate_k(state)
    )
    return {"keyword_results": _filter_hits(hits, state.get("filters", {}))}


@traced(
    "fusion",
    lambda u: {"fused": len(u["fused_results"])},
    inputs=lambda s: {
        "vector_hits": len(s.get("vector_results", [])),
        "keyword_hits": len(s.get("keyword_results", [])),
        "fusion_k": _retrieval_config(s).get("fusion_k", 0),
    },
)
async def fusion(state: AgentState) -> dict[str, Any]:
    fused = fuse_hits(
        state.get("vector_results", []),
        state.get("keyword_results", []),
        _retrieval_config(state).get("fusion_k", 0),
    )
    return {"fused_results": fused}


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
async def rerank(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    config = _retrieval_config(state)
    fused = state.get("fused_results", [])
    top_k = int(config.get("top_k", 0))
    passthrough = {"reranked_results": fused[:top_k]}
    if not fused or not config.get("rerank") or deps.reranker is None:
        return passthrough
    try:
        hits = await deps.reranker.arerank(
            str(config.get("query", "")),
            [f"{h['title']}\n{h['text']}" for h in fused],
            top_n=top_k,
        )
    except ModelGatewayError as exc:
        return degraded(passthrough, f"重排失败，沿用融合顺序：{exc}")
    return {
        "reranked_results": [{**fused[h.index], "rerank_score": h.score} for h in hits],
    }


def _evaluate_summary(update: dict[str, Any]) -> dict[str, Any]:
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


def _evaluate_input(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    return {
        "hits": len(state.get("reranked_results", [])),
        "threshold": runtime.context.settings.agent_evidence_threshold,
        "retry": state.get("retrieval_retry", 0),
    }


@traced(
    "evaluate_retrieval",
    _evaluate_summary,
    inputs=_evaluate_input,
)
async def evaluate_retrieval(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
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
