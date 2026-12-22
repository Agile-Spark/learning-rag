"""节点。build_nodes 用依赖把需要依赖的节点实例化，返回 {节点名: 可调用对象}。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.nodes.answer import (
    assemble_context,
    make_generate_answer,
    quality_gate,
    validate_answer,
)
from rag_agent.agent.nodes.finish import format_response, make_persist_trace
from rag_agent.agent.nodes.initialize import initialize
from rag_agent.agent.nodes.retrieve import (
    fusion,
    make_dense_retrieval,
    make_evaluate_retrieval,
    make_rerank,
    make_sparse_retrieval,
)
from rag_agent.agent.nodes.understand import (
    make_classify_intent,
    make_plan_query,
    make_rewrite_query,
)
from rag_agent.agent.state import AgentState

Node = Callable[[AgentState], dict[str, Any]]


def build_nodes(deps: AgentDeps) -> dict[str, Node]:
    return {
        "initialize": initialize,
        "classify_intent": make_classify_intent(deps),
        "rewrite_query": make_rewrite_query(deps),
        "plan_query": make_plan_query(deps),
        "dense_retrieval": make_dense_retrieval(deps),
        "sparse_retrieval": make_sparse_retrieval(deps),
        "fusion": fusion,
        "rerank": make_rerank(deps),
        "evaluate_retrieval": make_evaluate_retrieval(deps),
        "assemble_context": assemble_context,
        "generate_answer": make_generate_answer(deps),
        "validate_answer": validate_answer,
        "quality_gate": quality_gate,
        "format_response": format_response,
        "persist_trace": make_persist_trace(deps),
    }
