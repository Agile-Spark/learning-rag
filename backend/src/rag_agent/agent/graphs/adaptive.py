"""Adaptive 隔离子图：prepare → Send(run_action) → merge → evaluate，缺失路在预算内重试。"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.nodes.adaptive import (
    adaptive_evaluate,
    adaptive_merge,
    adaptive_prepare,
    adaptive_run_action,
)
from rag_agent.agent.state import merge_trace


class AdaptiveInput(TypedDict, total=False):
    question: str
    rewritten_query: str
    category: str
    need: dict[str, Any]
    actions: list[dict[str, Any]]


class AdaptiveState(TypedDict, total=False):
    # 父状态传入
    question: str
    rewritten_query: str
    category: str
    need: dict[str, Any]
    actions: list[dict[str, Any]]
    # 子图私有状态
    lanes: list[dict[str, Any]]
    round_lanes: Annotated[list[dict[str, Any]], operator.add]
    pending_tasks: list[dict[str, Any]]
    retry_lane_ids: list[str]
    adaptive_retry: int
    # 回写父状态的输出
    reranked_results: list[dict[str, Any]]
    evidence_score: float
    evidence_sufficient: bool
    evidence_audit: dict[str, Any]
    partial: bool
    coverage_gaps: list[str]
    next_action: str
    fixed_reply: str
    trace: Annotated[list[dict[str, Any]], merge_trace]


class AdaptiveOutput(TypedDict, total=False):
    reranked_results: list[dict[str, Any]]
    evidence_score: float
    evidence_sufficient: bool
    evidence_audit: dict[str, Any]
    partial: bool
    coverage_gaps: list[str]
    next_action: str
    fixed_reply: str
    trace: list[dict[str, Any]]


def dispatch_adaptive_actions(state: AdaptiveState) -> list[Send] | str:
    tasks = state.get("pending_tasks") or []
    if not tasks:
        return "adaptive_merge"
    category = state.get("category", "")
    return [Send("adaptive_run_action", {"task": task, "category": category}) for task in tasks]


def after_adaptive_evaluate(state: AdaptiveState) -> str:
    if state.get("next_action") == "retry_missing":
        return "adaptive_prepare"
    return END


def build_adaptive_graph() -> CompiledStateGraph:
    builder = StateGraph(
        AdaptiveState,
        context_schema=AgentDeps,
        input_schema=AdaptiveInput,
        output_schema=AdaptiveOutput,
    )
    builder.add_node("adaptive_prepare", adaptive_prepare)
    builder.add_node("adaptive_run_action", adaptive_run_action)
    builder.add_node("adaptive_merge", adaptive_merge)
    builder.add_node("adaptive_evaluate", adaptive_evaluate)
    builder.add_edge(START, "adaptive_prepare")
    builder.add_conditional_edges(
        "adaptive_prepare",
        dispatch_adaptive_actions,
        ["adaptive_run_action", "adaptive_merge"],
    )
    builder.add_edge("adaptive_run_action", "adaptive_merge")
    builder.add_edge("adaptive_merge", "adaptive_evaluate")
    builder.add_conditional_edges(
        "adaptive_evaluate",
        after_adaptive_evaluate,
        ["adaptive_prepare", END],
    )
    return builder.compile(checkpointer=False)
