"""图的状态。

messages 由 checkpointer 按 session（thread_id）持久化，是多轮对话的历史；
其余字段属于「当前这一次请求」，由 initialize 节点在每次请求开头重置。
"""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.graph.message import add_messages

from rag_agent.models.schemas import ChatMessage

HISTORY_MESSAGES = 8  # 带进提示词的历史条数（4 轮）
RESET_KEY = "_reset"


def merge_trace(
    old: list[dict[str, Any]] | None, new: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """节点轨迹的 reducer：普通更新是追加；以 {_reset: True} 开头的更新表示新请求，清掉旧轨迹。"""
    if new and new[0].get(RESET_KEY):
        return list(new[1:])
    return [*(old or []), *new]


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]

    # initialize
    request_id: str
    user_id: str
    session_id: str
    question: str
    category: str
    started_at: float
    # fast_route
    intent: str
    need_retrieval: bool
    needs_plan: bool
    # plan
    rewritten_query: str
    mode: str
    need: dict[str, Any]
    plan: dict[str, Any]
    actions: list[dict[str, Any]]
    knowledge_ids: list[str]
    retrieval_config: dict[str, Any]
    filters: dict[str, Any]
    lanes: list[dict[str, Any]]
    retry_lane_ids: list[str]
    adaptive_retry: int
    react_steps: list[dict[str, Any]]
    coverage_gaps: list[str]
    partial: bool
    fixed_reply: str
    # 检索
    vector_results: list[dict[str, Any]]
    keyword_results: list[dict[str, Any]]
    fused_results: list[dict[str, Any]]
    reranked_results: list[dict[str, Any]]
    evidence_score: float
    evidence_sufficient: bool
    evidence_audit: dict[str, Any]
    # 生成
    context: str
    citations: list[dict[str, Any]]
    answer: str
    high_risk: bool
    validation_result: dict[str, Any]
    retry_count: int
    retrieval_retry: int
    next_action: str
    # 收尾
    response: dict[str, Any]
    trace_id: str
    trace_record: dict[str, Any]
    trace: Annotated[list[dict[str, Any]], merge_trace]


def history_of(state: AgentState) -> list[ChatMessage]:
    """当前问题之前的对话历史（最近 HISTORY_MESSAGES 条）。当前问题是 messages 里的最后一条。"""
    messages = list(state.get("messages", []))[:-1]
    history: list[ChatMessage] = []
    for message in messages[-HISTORY_MESSAGES:]:
        if isinstance(message, HumanMessage):
            history.append(ChatMessage("user", str(message.content)))
        elif isinstance(message, AIMessage):
            history.append(ChatMessage("assistant", str(message.content)))
    return history
