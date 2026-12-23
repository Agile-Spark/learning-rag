"""收尾：format_response（整理响应、写入对话历史）、persist_trace（落库执行轨迹）。"""

from __future__ import annotations

import logging
import time
from typing import Any

from langchain_core.messages import AIMessage

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.state import AgentState
from rag_agent.agent.tracing import degraded, traced

logger = logging.getLogger(__name__)


@traced(
    "format_response",
    lambda u: {"citations": len(u["response"]["citations"])},
    inputs=lambda s: {
        "answer_chars": len(s.get("answer", "")),
        "cited": s.get("validation_result", {}).get("cited", []),
    },
)
def format_response(state: AgentState) -> dict[str, Any]:
    validation = state.get("validation_result", {})
    cited = set(validation.get("cited", []))
    citations = [c for c in state.get("citations", []) if c["index"] in cited]
    degraded_steps = [
        step["node"] for step in state.get("trace", []) if step.get("status") == "degraded"
    ]
    answer = state.get("answer", "")
    response = {
        "answer": answer,
        "citations": citations,
        # 进入提示词的检索原文，供评测计算 RAGAS 上下文指标；问答页只用 citations。
        "contexts": [
            str(c.get("text", ""))
            for c in state.get("citations", [])
            if str(c.get("text", "")).strip()
        ],
        "intent": state.get("intent", ""),
        "rewritten_query": state.get("rewritten_query", ""),
        "evidence_score": state.get("evidence_score", 0.0),
        "evidence_sufficient": state.get("evidence_sufficient", False),
        "validation": {
            "passed": validation.get("passed", False),
            "issues": validation.get("issues", []),
            "warnings": validation.get("warnings", []),
            "fallback": bool(validation.get("fallback")),
        },
        "retry_count": state.get("retry_count", 0),
        "degraded": degraded_steps,
    }
    # 引用与 trace_id 跟着这条回答一起存进对话历史，刷新页面后还能看到
    message = AIMessage(
        answer, additional_kwargs={"citations": citations, "trace_id": state.get("trace_id", "")}
    )
    return {"response": response, "messages": [message]}


def make_persist_trace(deps: AgentDeps):
    @traced(
        "persist_trace",
        lambda u: {"trace_id": u["trace_id"]},
        inputs=lambda s: {"steps": len(s.get("trace", []))},
    )
    def persist_trace(state: AgentState) -> dict[str, Any]:
        trace_id = state["trace_id"]
        update: dict[str, Any] = {"trace_id": trace_id}
        if deps.traces is None:
            return update
        try:
            deps.traces.save(
                {
                    "trace_id": trace_id,
                    "request_id": state["request_id"],
                    "session_id": state["session_id"],
                    "user_id": state["user_id"],
                    "question": state["question"],
                    "intent": state.get("intent"),
                    "status": "ok",
                    "answer": state.get("answer"),
                    "steps": state.get("trace", []),
                    "latency_ms": int((time.time() - state["started_at"]) * 1000),
                }
            )
        except Exception as exc:  # 轨迹写失败不能让用户拿不到回答
            logger.exception("轨迹落库失败 trace_id=%s", trace_id)
            return degraded(update, f"轨迹落库失败：{exc}")
        return update

    return persist_trace
