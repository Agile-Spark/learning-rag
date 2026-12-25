"""initialize：用户请求 → request_id、user_id、session_id，并重置本次请求的状态。"""

from __future__ import annotations

import time
import uuid
from typing import Any

from langchain_core.messages import HumanMessage

from rag_agent.agent.state import AgentState
from rag_agent.agent.tracing import traced


def _summary(update: dict[str, Any]) -> dict[str, Any]:
    return {"request_id": update["request_id"], "session_id": update["session_id"]}


@traced(
    "initialize",
    _summary,
    reset=True,
    inputs=lambda s: {"question": s.get("question", ""), "category": s.get("category", "")},
)
def initialize(state: AgentState) -> dict[str, Any]:
    question = (state.get("question") or "").strip()
    if not question:
        raise ValueError("question 不能为空")
    user_id = (state.get("user_id") or "").strip()
    session_id = (state.get("session_id") or "").strip()
    request_id = (state.get("request_id") or "").strip()
    if not user_id or not session_id or not request_id:
        raise ValueError("缺少可信执行上下文")
    return {
        "request_id": request_id,
        "user_id": user_id,
        "session_id": session_id,
        "question": question,
        "category": (state.get("category") or "").strip(),
        "started_at": time.time(),
        "trace_id": uuid.uuid4().hex,
        # 以下是上一次请求遗留的状态（checkpoint 会保留），统一清空
        "intent": "",
        "need_retrieval": False,
        "needs_plan": False,
        "rewritten_query": "",
        "mode": "",
        "need": {},
        "plan": {},
        "actions": [],
        "knowledge_ids": [],
        "retrieval_config": {},
        "filters": {},
        "lanes": [],
        "retry_lane_ids": [],
        "adaptive_retry": 0,
        "react_steps": [],
        "coverage_gaps": [],
        "partial": False,
        "fixed_reply": "",
        "vector_results": [],
        "keyword_results": [],
        "fused_results": [],
        "reranked_results": [],
        "evidence_score": 0.0,
        "evidence_sufficient": False,
        "evidence_audit": {},
        "context": "",
        "citations": [],
        "answer": "",
        "high_risk": False,
        "validation_result": {},
        "retry_count": 0,
        "retrieval_retry": 0,
        "next_action": "",
        "response": {},
        "trace_record": {},
        "messages": [HumanMessage(question)],
    }
