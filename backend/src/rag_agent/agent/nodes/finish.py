"""收尾：format_response（整理响应、写入对话历史）、persist_trace（落库执行轨迹）。"""

from __future__ import annotations

import time
from typing import Any

from langchain_core.messages import AIMessage

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.state import AgentState
from rag_agent.agent.tracing import traced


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
    audit = state.get("evidence_audit") or {}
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
        "mode": state.get("mode", ""),
        "task": (state.get("need") or {}).get("task", ""),
        "evidence_kind": (state.get("need") or {}).get("evidence_kind", ""),
        "partial": bool(state.get("partial")),
        "coverage_gaps": list(state.get("coverage_gaps") or []),
        "rewritten_query": state.get("rewritten_query", ""),
        "evidence_score": state.get("evidence_score", 0.0),
        "evidence_sufficient": state.get("evidence_sufficient", False),
        # 取证审计（相关性 / 条件覆盖 / 冲突 / 取证预算）只在内部响应里，公开投影会裁掉。
        "evidence_audit": {
            "verdict": audit.get("verdict", ""),
            "covered": audit.get("covered", []),
            "missing": audit.get("missing", []),
            "covered_evidence": audit.get("covered_evidence", []),
            "conflicts": audit.get("conflicts", []),
            "attempts": audit.get("attempts", 0),
            "max_attempts": audit.get("max_attempts", 0),
        },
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
        # 只组装记录，真正落库由 runtime 在发出 done 之后异步执行，避免拖住主链路。
        update["trace_record"] = {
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
        return update

    return persist_trace
