"""Adaptive：按计划并行执行各路动作，只重试缺失路。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.evidence import score_hits
from rag_agent.agent.planning.types import MAX_ADAPTIVE_RETRIES, TOP_K
from rag_agent.agent.state import AgentState
from rag_agent.agent.tools.actions import run_action
from rag_agent.agent.tracing import traced


def _lane_ok(lane: dict[str, Any], *, query: str, threshold: float) -> bool:
    if lane.get("type") == "list_documents":
        return bool(lane.get("hits"))
    _, sufficient = score_hits(lane.get("hits") or [], query=query, threshold=threshold)
    return sufficient


def make_execute_adaptive(deps: AgentDeps):
    @traced(
        "execute_adaptive",
        lambda u: {
            "lanes": len(u.get("lanes") or []),
            "hits": len(u.get("reranked_results") or []),
        },
        inputs=lambda s: {
            "actions": [a.get("type") for a in s.get("actions") or []],
            "retry_ids": s.get("retry_lane_ids") or [],
        },
    )
    def execute_adaptive(state: AgentState) -> dict[str, Any]:
        actions = list(state.get("actions") or [])
        retry_ids = set(state.get("retry_lane_ids") or [])
        previous = {lane["id"]: lane for lane in state.get("lanes") or []}
        category = state.get("category", "")
        pending = [action for action in actions if not retry_ids or action.get("id") in retry_ids]

        def _run(action: dict[str, Any]) -> dict[str, Any]:
            result = run_action(deps, action, category=category, top_k=TOP_K)
            return {
                "id": action["id"],
                "type": action["type"],
                "query": action.get("query", ""),
                "ok": result["ok"],
                "hits": result["hits"],
            }

        fresh: dict[str, dict[str, Any]] = {}
        if pending:
            with ThreadPoolExecutor(max_workers=min(len(pending), 4)) as pool:
                for lane in pool.map(_run, pending):
                    fresh[lane["id"]] = lane
        lanes = []
        hits: list[dict[str, Any]] = []
        seen: set[str] = set()
        for action in actions:
            lane = fresh.get(action["id"]) or previous.get(action["id"])
            if lane is None:
                lane = {"id": action["id"], "type": action["type"], "ok": False, "hits": []}
            lanes.append(lane)
            for hit in lane.get("hits") or []:
                chunk_id = str(hit.get("chunk_id"))
                if chunk_id not in seen:
                    seen.add(chunk_id)
                    hits.append(hit)
        return {"lanes": lanes, "reranked_results": hits, "retry_lane_ids": []}

    return execute_adaptive


def make_evaluate_adaptive(deps: AgentDeps):
    @traced(
        "evaluate_adaptive",
        lambda u: {
            "evidence_sufficient": u["evidence_sufficient"],
            "missing": u.get("retry_lane_ids") or [],
            "next_action": u["next_action"],
        },
        inputs=lambda s: {"lanes": len(s.get("lanes") or []), "retry": s.get("adaptive_retry", 0)},
    )
    def evaluate_adaptive(state: AgentState) -> dict[str, Any]:
        query = state.get("rewritten_query") or state.get("question", "")
        threshold = deps.settings.agent_evidence_threshold
        lanes = list(state.get("lanes") or [])
        missing = [
            lane["id"]
            for lane in lanes
            if not _lane_ok(lane, query=str(lane.get("query") or query), threshold=threshold)
        ]
        hits = state.get("reranked_results") or []
        score, any_ok = score_hits(hits, query=query, threshold=threshold)
        if any(lane.get("type") == "list_documents" and lane.get("hits") for lane in lanes):
            score, any_ok = 1.0, True
        retry = state.get("adaptive_retry", 0)
        if missing and retry < MAX_ADAPTIVE_RETRIES:
            return {
                "evidence_score": score,
                "evidence_sufficient": False,
                "retry_lane_ids": missing,
                "adaptive_retry": retry + 1,
                "coverage_gaps": missing,
                "next_action": "retry_missing",
            }
        if not any_ok:
            return {
                "evidence_score": score,
                "evidence_sufficient": False,
                "retry_lane_ids": [],
                "coverage_gaps": missing,
                "fixed_reply": "no_evidence",
                "next_action": "refuse",
            }
        return {
            "evidence_score": score,
            "evidence_sufficient": True,
            "retry_lane_ids": [],
            "coverage_gaps": missing,
            "partial": bool(missing),
            "next_action": "continue",
        }

    return evaluate_adaptive
