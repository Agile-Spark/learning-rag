"""Agentic 隔离子图：START → agentic_decide ⇄ agentic_tool → agentic_audit → END。"""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.nodes.agentic import agentic_audit, agentic_decide, agentic_tool
from rag_agent.agent.state import merge_trace


class AgenticInput(TypedDict, total=False):
    question: str
    rewritten_query: str
    category: str
    need: dict[str, Any]
    messages: list[AnyMessage]


class AgenticState(TypedDict, total=False):
    # 父状态传入
    question: str
    rewritten_query: str
    category: str
    need: dict[str, Any]
    messages: list[AnyMessage]
    # 子图私有状态
    deadline_at: float
    iteration: int
    tool_calls: int
    consecutive_dups: int
    observations: list[str]
    seen_calls: list[str]
    seen_chunks: list[str]
    hits: list[dict[str, Any]]
    pending_action: dict[str, Any] | None
    stop_reason: str
    consecutive_tool_failures: int
    tool_errors: list[dict[str, Any]]
    tool_successes: int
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


class AgenticOutput(TypedDict, total=False):
    reranked_results: list[dict[str, Any]]
    evidence_score: float
    evidence_sufficient: bool
    evidence_audit: dict[str, Any]
    partial: bool
    coverage_gaps: list[str]
    next_action: str
    fixed_reply: str
    trace: list[dict[str, Any]]


def after_agentic_decide(state: AgenticState) -> str:
    if state.get("pending_action"):
        return "agentic_tool"
    if state.get("stop_reason"):
        return "agentic_audit"
    return "agentic_decide"


def after_agentic_tool(state: AgenticState) -> str:
    return "agentic_audit" if state.get("stop_reason") else "agentic_decide"


def build_agentic_graph() -> CompiledStateGraph:
    builder = StateGraph(
        AgenticState,
        context_schema=AgentDeps,
        input_schema=AgenticInput,
        output_schema=AgenticOutput,
    )
    builder.add_node("agentic_decide", agentic_decide)
    builder.add_node("agentic_tool", agentic_tool)
    builder.add_node("agentic_audit", agentic_audit)
    builder.add_edge(START, "agentic_decide")
    builder.add_conditional_edges(
        "agentic_decide",
        after_agentic_decide,
        ["agentic_tool", "agentic_decide", "agentic_audit"],
    )
    builder.add_conditional_edges(
        "agentic_tool", after_agentic_tool, ["agentic_decide", "agentic_audit"]
    )
    builder.add_edge("agentic_audit", END)
    return builder.compile(checkpointer=False)
