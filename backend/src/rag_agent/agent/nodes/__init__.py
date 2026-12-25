"""节点。build_nodes 用依赖把需要依赖的节点实例化，返回 {节点名: 可调用对象}。"""

from __future__ import annotations

from typing import Any, Protocol

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.nodes.adaptive import make_evaluate_adaptive, make_execute_adaptive
from rag_agent.agent.nodes.agentic import make_execute_agentic
from rag_agent.agent.nodes.answer import (
    assemble_context,
    make_generate_answer,
    make_validate_answer,
    quality_gate,
)
from rag_agent.agent.nodes.bypass import make_reply_chitchat, reply_fixed
from rag_agent.agent.nodes.finish import format_response, make_persist_trace
from rag_agent.agent.nodes.initialize import initialize
from rag_agent.agent.nodes.plan import make_plan_request, make_prepare_standard
from rag_agent.agent.nodes.retrieve import (
    fusion,
    make_dense_retrieval,
    make_evaluate_retrieval,
    make_rerank,
    make_sparse_retrieval,
)
from rag_agent.agent.nodes.route import make_fast_route
from rag_agent.agent.state import AgentState


class Node(Protocol):
    def __call__(self, state: AgentState) -> dict[str, Any]: ...


def build_nodes(deps: AgentDeps) -> dict[str, Node]:
    return {
        "initialize": initialize,
        "fast_route": make_fast_route(deps),
        "plan_request": make_plan_request(deps),
        "prepare_standard": make_prepare_standard(deps),
        "dense_retrieval": make_dense_retrieval(deps),
        "sparse_retrieval": make_sparse_retrieval(deps),
        "fusion": fusion,
        "rerank": make_rerank(deps),
        "evaluate_retrieval": make_evaluate_retrieval(deps),
        "execute_adaptive": make_execute_adaptive(deps),
        "evaluate_adaptive": make_evaluate_adaptive(deps),
        "execute_agentic": make_execute_agentic(deps),
        "reply_chitchat": make_reply_chitchat(deps),
        "reply_fixed": reply_fixed,
        "assemble_context": assemble_context,
        "generate_answer": make_generate_answer(deps),
        "validate_answer": make_validate_answer(deps),
        "quality_gate": quality_gate,
        "format_response": format_response,
        "persist_trace": make_persist_trace(deps),
    }
