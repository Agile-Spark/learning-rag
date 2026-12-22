"""RAG 问答图。

主流程（需要查知识库）：
    initialize → classify_intent → rewrite_query → plan_query
      → dense_retrieval ┐
      → sparse_retrieval ┴→ fusion → rerank → evaluate_retrieval
      → assemble_context → generate_answer → validate_answer → quality_gate
      → format_response → persist_trace → END

分支：
    classify_intent：寒暄 / 超范围 → 直接 generate_answer（跳过检索）
    evaluate_retrieval：证据不足且改写过查询 → 回到 plan_query 重试一次
    quality_gate：校验未通过 → 回到 generate_answer 重试一次，仍不通过则输出条文原文兜底
"""

from __future__ import annotations

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.nodes import build_nodes
from rag_agent.agent.routers import after_classify, after_evaluate, after_gate
from rag_agent.agent.state import AgentState


def build_rag_graph(
    deps: AgentDeps, checkpointer: BaseCheckpointSaver | None
) -> CompiledStateGraph:
    builder = StateGraph(AgentState)
    for name, node in build_nodes(deps).items():
        builder.add_node(name, node)

    builder.add_edge(START, "initialize")
    builder.add_edge("initialize", "classify_intent")
    builder.add_conditional_edges(
        "classify_intent", after_classify, ["rewrite_query", "generate_answer"]
    )
    builder.add_edge("rewrite_query", "plan_query")
    # 向量路与 BM25 路并行，都完成后再融合
    builder.add_edge("plan_query", "dense_retrieval")
    builder.add_edge("plan_query", "sparse_retrieval")
    builder.add_edge(["dense_retrieval", "sparse_retrieval"], "fusion")
    builder.add_edge("fusion", "rerank")
    builder.add_edge("rerank", "evaluate_retrieval")
    builder.add_conditional_edges(
        "evaluate_retrieval", after_evaluate, ["plan_query", "assemble_context"]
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
