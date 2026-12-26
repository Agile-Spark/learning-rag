"""Adaptive：按计划并行执行各路动作（隔离子图的四个叶子节点），只重试缺失路。

并发由 LangGraph 的 Send 与 max_concurrency 配置驱动，单路异常降级为固定形态的失败 lane，
不打断其他并行路或整个子图。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from langgraph.runtime import Runtime
from langgraph.types import Overwrite

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.evidence import score_hits
from rag_agent.agent.evidence_audit import audit_evidence, documents_mode, key_conditions
from rag_agent.agent.planning.types import MAX_ADAPTIVE_RETRIES, TOP_K
from rag_agent.agent.tools.actions import aexecute_action
from rag_agent.agent.tracing import degraded, traced

if TYPE_CHECKING:
    from rag_agent.agent.graphs.adaptive import AdaptiveState


def _lane_ok(lane: dict[str, Any], *, query: str, threshold: float) -> bool:
    if lane.get("type") == "list_documents":
        return bool(lane.get("hits"))
    _, sufficient = score_hits(lane.get("hits") or [], query=query, threshold=threshold)
    return sufficient


@traced(
    "adaptive_prepare",
    lambda u: {"tasks": len(u.get("pending_tasks") or [])},
    inputs=lambda s: {
        "actions": [a.get("type") for a in s.get("actions") or []],
        "retry_ids": s.get("retry_lane_ids") or [],
    },
)
async def adaptive_prepare(state: AdaptiveState) -> dict[str, Any]:
    actions = list(state.get("actions") or [])
    retry_ids = set(state.get("retry_lane_ids") or [])
    pending = [
        {"order": index, "action": action}
        for index, action in enumerate(actions)
        if not retry_ids or action.get("id") in retry_ids
    ]
    return {"pending_tasks": pending, "round_lanes": Overwrite([])}


def _action_input(state: dict[str, Any]) -> dict[str, Any]:
    task = state.get("task") or {}
    action = task.get("action") or {}
    return {
        "order": task.get("order", 0),
        "id": action.get("id", ""),
        "type": action.get("type", ""),
        "query": action.get("query", ""),
    }


def _action_summary(update: dict[str, Any]) -> dict[str, Any]:
    lanes = update.get("round_lanes") or []
    lane = lanes[0] if lanes else {}
    summary = {
        "order": lane.get("order", 0),
        "id": lane.get("id", ""),
        "ok": bool(lane.get("ok")),
        "hits": len(lane.get("hits") or []),
    }
    if lane.get("error"):
        summary["error"] = lane["error"]
    return summary


@traced(
    "adaptive_run_action",
    _action_summary,
    inputs=_action_input,
)
async def adaptive_run_action(state: dict[str, Any], runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    task = dict(state.get("task") or {})
    action = dict(task.get("action") or {})
    order = int(task.get("order", 0))
    category = str(state.get("category") or "")
    lane: dict[str, Any] = {
        "order": order,
        "id": action.get("id", ""),
        "type": action.get("type", ""),
        "query": action.get("query", ""),
        "ok": False,
        "hits": [],
    }
    result = await aexecute_action(deps, action, category=category, top_k=TOP_K)
    if result.get("error_code"):
        lane["error"] = result["error_code"]
        reason = (
            f"动作 {action.get('id', '')}({action.get('type', '')}) "
            f"执行失败：{result['error_code']}"
        )
        return degraded({"round_lanes": [lane]}, reason)
    lane["ok"] = bool(result.get("ok"))
    lane["hits"] = list(result.get("hits") or [])
    return {"round_lanes": [lane]}


@traced(
    "adaptive_merge",
    lambda u: {
        "lanes": len(u.get("lanes") or []),
        "hits": len(u.get("reranked_results") or []),
    },
    inputs=lambda s: {
        "lanes": len(s.get("lanes") or []),
        "round_lanes": len(s.get("round_lanes") or []),
    },
)
async def adaptive_merge(state: AdaptiveState) -> dict[str, Any]:
    actions = list(state.get("actions") or [])
    merged: dict[str, dict[str, Any]] = {lane["id"]: lane for lane in state.get("lanes") or []}
    for lane in state.get("round_lanes") or []:
        merged[lane["id"]] = lane
    lanes: list[dict[str, Any]] = []
    for index, action in enumerate(actions):
        lane = merged.get(action["id"])
        if lane is None:
            lane = {
                "order": index,
                "id": action["id"],
                "type": action.get("type", ""),
                "query": action.get("query", ""),
                "ok": False,
                "hits": [],
            }
        else:
            # 同 ID 的最新 lane 覆盖该 ID 的所有动作，但每个位置保留原动作下标，避免重排。
            lane = {**lane, "order": index}
        lanes.append(lane)
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    for lane in lanes:
        for hit in lane.get("hits") or []:
            chunk_id = str(hit.get("chunk_id"))
            if chunk_id not in seen:
                seen.add(chunk_id)
                hits.append(hit)
    return {"lanes": lanes, "reranked_results": hits, "pending_tasks": []}


def _evaluate_summary(update: dict[str, Any]) -> dict[str, Any]:
    audit = update["evidence_audit"]
    return {
        "evidence_sufficient": update["evidence_sufficient"],
        "missing": update.get("retry_lane_ids") or [],
        "next_action": update["next_action"],
        "verdict": audit["verdict"],
        "conflicts": len(audit["conflicts"]),
    }


@traced(
    "adaptive_evaluate",
    _evaluate_summary,
    inputs=lambda s: {"lanes": len(s.get("lanes") or []), "retry": s.get("adaptive_retry", 0)},
)
async def adaptive_evaluate(state: AdaptiveState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    query = state.get("rewritten_query") or state.get("question", "")
    threshold = deps.settings.agent_evidence_threshold
    lanes = list(state.get("lanes") or [])
    missing = [
        lane["id"]
        for lane in lanes
        if not _lane_ok(lane, query=str(lane.get("query") or query), threshold=threshold)
    ]
    hits = state.get("reranked_results") or []
    need = state.get("need") or {}
    audit = audit_evidence(
        state.get("question", "") or query,
        hits,
        query=query,
        threshold=threshold,
        conditions=key_conditions(need),
        attempts=state.get("adaptive_retry", 0) + 1,
        max_attempts=MAX_ADAPTIVE_RETRIES + 1,
        underspecified=bool((need.get("signals") or {}).get("underspecified")),
        documents=documents_mode(need),
    )
    verdict = audit["verdict"]
    # 某一路取证没拿到证据时，也要把这个缺口记录下来（旧行为保留 partial）。
    lane_gaps = [str(lane.get("query") or query) for lane in lanes if lane["id"] in missing]
    gaps = list(dict.fromkeys([*audit["gaps"], *lane_gaps]))
    audit = {**audit, "gaps": gaps}
    update: dict[str, Any] = {
        "evidence_score": audit["relevance"],
        "evidence_sufficient": verdict in ("sufficient", "partial"),
        "evidence_audit": audit,
        "coverage_gaps": gaps,
        "partial": verdict == "partial" or bool(lane_gaps),
        "retry_lane_ids": [],
        "next_action": "continue",
    }
    wants_retry = audit["next_action"] == "retry" or (bool(missing) and audit["budget_left"])
    if wants_retry:
        update["retry_lane_ids"] = missing or [lane["id"] for lane in lanes]
        update["adaptive_retry"] = state.get("adaptive_retry", 0) + 1
        update["next_action"] = "retry_missing"
        update["coverage_gaps"] = gaps or missing
        update["evidence_sufficient"] = False
        update["partial"] = False
        return update
    if audit["next_action"] in ("refuse", "clarify"):
        update["fixed_reply"] = "no_evidence" if audit["next_action"] == "refuse" else "clarify"
        update["next_action"] = audit["next_action"]
        update["evidence_sufficient"] = False
        update["partial"] = False
    return update
