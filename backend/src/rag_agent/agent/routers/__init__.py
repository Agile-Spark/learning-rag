"""条件边的路由函数：只看状态，返回下一个节点名。"""

from __future__ import annotations

from rag_agent.agent.state import AgentState


def after_classify(state: AgentState) -> str:
    """需要查知识库的走完整检索链路；寒暄与超范围问题直接去生成。"""
    return "rewrite_query" if state.get("need_retrieval") else "generate_answer"


def after_evaluate(state: AgentState) -> str:
    """证据不足且还能重试：回到 plan_query 换个查询再检索；否则继续组装上下文。"""
    return "plan_query" if state.get("next_action") == "retry_retrieval" else "assemble_context"


def after_gate(state: AgentState) -> str:
    """校验未通过且还能重试：回到生成；否则收尾（兜底答案已在 quality_gate 里生成）。"""
    return "generate_answer" if state.get("next_action") == "regenerate" else "format_response"
