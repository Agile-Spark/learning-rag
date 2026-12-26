"""节点：顶层函数，依赖经 LangGraph Runtime[AgentDeps] 注入。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from rag_agent.agent.nodes.answer import (
    assemble_context,
    generate_answer,
    quality_gate,
    validate_answer,
)
from rag_agent.agent.nodes.bypass import chitchat_fallback, reply_chitchat, reply_fixed
from rag_agent.agent.nodes.finish import format_response, persist_trace
from rag_agent.agent.nodes.initialize import initialize
from rag_agent.agent.nodes.plan import plan_request, prepare_standard
from rag_agent.agent.nodes.retrieve import (
    dense_retrieval,
    evaluate_retrieval,
    fusion,
    rerank,
    sparse_retrieval,
)
from rag_agent.agent.nodes.route import fast_route

Node = Callable[..., Awaitable[dict[str, Any]]]


def build_nodes() -> dict[str, Node]:
    return {
        "initialize": initialize,
        "fast_route": fast_route,
        "plan_request": plan_request,
        "prepare_standard": prepare_standard,
        "dense_retrieval": dense_retrieval,
        "sparse_retrieval": sparse_retrieval,
        "fusion": fusion,
        "rerank": rerank,
        "evaluate_retrieval": evaluate_retrieval,
        "reply_chitchat": reply_chitchat,
        "chitchat_fallback": chitchat_fallback,
        "reply_fixed": reply_fixed,
        "assemble_context": assemble_context,
        "generate_answer": generate_answer,
        "validate_answer": validate_answer,
        "quality_gate": quality_gate,
        "format_response": format_response,
        "persist_trace": persist_trace,
    }
