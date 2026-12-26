"""条件边：按状态把请求送到对应分支，分支之间不互相调用。"""

from __future__ import annotations

from rag_agent.agent.planning.types import MAX_CHITCHAT_TRIES
from rag_agent.agent.state import AgentState


def after_route(state: AgentState) -> str:
    intent = state.get("intent")
    if intent == "chitchat":
        return "reply_chitchat"
    if intent == "out_of_scope":
        return "reply_fixed"
    return "plan_request" if state.get("needs_plan") else "prepare_standard"


def after_plan(state: AgentState) -> str | list[str]:
    mode = state.get("mode") or "standard"
    if mode == "adaptive":
        return "execute_adaptive"
    if mode == "agentic":
        return "execute_agentic"
    return ["dense_retrieval", "sparse_retrieval"]


def after_standard(state: AgentState) -> str:
    action = state.get("next_action")
    if action == "retry_retrieval":
        return "prepare_standard"
    if action in ("refuse", "clarify"):
        return "reply_fixed"
    return "assemble_context"


def after_chitchat(state: AgentState) -> str:
    if (state.get("answer") or "").strip():
        return "format_response"
    if state.get("chitchat_attempt", 0) < MAX_CHITCHAT_TRIES:
        return "reply_chitchat"
    return "chitchat_fallback"


def after_adaptive(state: AgentState) -> str:
    action = state.get("next_action")
    if action in ("refuse", "clarify"):
        return "reply_fixed"
    return "assemble_context"


def after_agentic(state: AgentState) -> str:
    action = state.get("next_action")
    return (
        "reply_fixed"
        if action in ("refuse", "clarify", "tool_unavailable") or state.get("fixed_reply")
        else "assemble_context"
    )


def after_gate(state: AgentState) -> str:
    return "generate_answer" if state.get("next_action") == "regenerate" else "format_response"
