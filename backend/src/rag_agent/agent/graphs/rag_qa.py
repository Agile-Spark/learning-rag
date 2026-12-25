"""RAG 问答图。

共享前缀：initialize → fast_route
旁路：chitchat → reply_chitchat（条件回边重试；成功 → format_response，超限 → chitchat_fallback）
      chitchat_fallback → format_response
      out_of_scope / 证据不足 → reply_fixed → format_response
知识路径：plan_request 或 prepare_standard
  → standard：dense/sparse → fusion → rerank → evaluate_retrieval
  → adaptive：execute_adaptive（子图：prepare → run_action → merge → evaluate）
  → agentic：execute_agentic（子图：decide ⇄ tool → audit）
汇合：assemble_context → generate_answer → validate_answer → quality_gate
收尾：format_response → persist_trace
"""

from __future__ import annotations

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.graphs.adaptive import build_adaptive_graph
from rag_agent.agent.graphs.agentic import build_agentic_graph
from rag_agent.agent.nodes import build_nodes
from rag_agent.agent.routers import (
    after_adaptive,
    after_agentic,
    after_chitchat,
    after_gate,
    after_plan,
    after_route,
    after_standard,
)
from rag_agent.agent.state import AgentState


def build_rag_graph(checkpointer: BaseCheckpointSaver | None) -> CompiledStateGraph:
    builder = StateGraph(AgentState, context_schema=AgentDeps)
    for name, node in build_nodes().items():
        builder.add_node(name, node)
    builder.add_node("execute_adaptive", build_adaptive_graph())
    builder.add_node("execute_agentic", build_agentic_graph())

    builder.add_edge(START, "initialize")
    builder.add_edge("initialize", "fast_route")
    builder.add_conditional_edges(
        "fast_route",
        after_route,
        ["reply_chitchat", "reply_fixed", "plan_request", "prepare_standard"],
    )
    builder.add_conditional_edges(
        "reply_chitchat",
        after_chitchat,
        ["reply_chitchat", "chitchat_fallback", "format_response"],
    )
    builder.add_edge("chitchat_fallback", "format_response")
    builder.add_edge("reply_fixed", "format_response")

    builder.add_conditional_edges(
        "plan_request",
        after_plan,
        ["dense_retrieval", "sparse_retrieval", "execute_adaptive", "execute_agentic"],
    )
    builder.add_conditional_edges(
        "prepare_standard",
        after_plan,
        ["dense_retrieval", "sparse_retrieval", "execute_adaptive", "execute_agentic"],
    )

    builder.add_edge(["dense_retrieval", "sparse_retrieval"], "fusion")
    builder.add_edge("fusion", "rerank")
    builder.add_edge("rerank", "evaluate_retrieval")
    builder.add_conditional_edges(
        "evaluate_retrieval",
        after_standard,
        ["prepare_standard", "reply_fixed", "assemble_context"],
    )

    builder.add_conditional_edges(
        "execute_adaptive",
        after_adaptive,
        ["reply_fixed", "assemble_context"],
    )
    builder.add_conditional_edges(
        "execute_agentic", after_agentic, ["reply_fixed", "assemble_context"]
    )

    builder.add_edge("assemble_context", "generate_answer")
    builder.add_edge("generate_answer", "validate_answer")
    builder.add_edge("validate_answer", "quality_gate")
    builder.add_conditional_edges(
        "quality_gate", after_gate, ["generate_answer", "format_response"]
    )
    builder.add_edge("format_response", "persist_trace")
    builder.add_edge("persist_trace", END)
    return builder.compile(checkpointer=checkpointer)
