"""旁路回复：寒暄、超范围、证据不足。不进入引用强校验。"""

from __future__ import annotations

from typing import Any

from langgraph.runtime import Runtime

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.evidence_audit import clarify_reply
from rag_agent.agent.planning.types import CHITCHAT_FALLBACK
from rag_agent.agent.state import AgentState, history_of
from rag_agent.agent.tracing import emit, traced, with_usage
from rag_agent.model_gateway.chat import closing_chat_stream
from rag_agent.rag.generation.prompts import (
    NO_EVIDENCE_REPLY,
    OUT_OF_SCOPE_REPLY,
    TOOL_UNAVAILABLE_REPLY,
    build_chitchat_messages,
)


def _emit(text: str) -> None:
    emit({"type": "token", "text": text})


def _validation() -> dict[str, Any]:
    return {"passed": True, "issues": [], "warnings": [], "cited": []}


@traced(
    "reply_chitchat",
    lambda u: {"answer_chars": len(u["answer"]), "attempt": u.get("chitchat_attempt", 0)},
    inputs=lambda s: {
        "question": s.get("question", ""),
        "attempt": s.get("chitchat_attempt", 0),
    },
)
async def reply_chitchat(state: AgentState, runtime: Runtime[AgentDeps]) -> dict[str, Any]:
    deps = runtime.context
    attempt = int(state.get("chitchat_attempt", 0))
    if attempt:
        emit({"type": "reset"})
    history = history_of(state)
    messages = build_chitchat_messages(state.get("question", ""), history)
    parts: list[str] = []
    stream = deps.chat.astream(messages, temperature=0.1)
    iterator = aiter(stream)
    async with closing_chat_stream(iterator):
        async for delta in iterator:
            parts.append(delta)
            emit({"type": "token", "text": delta})
    answer = "".join(parts).strip()
    return with_usage(
        {
            "chitchat_attempt": attempt + 1,
            "answer": answer,
            "citations": [],
            "context": "",
            "evidence_sufficient": False,
            "validation_result": _validation(),
        },
        model=stream.model,
        usage=stream.usage,
        estimated=stream.estimated,
        usage_status=getattr(stream, "usage_status", None),
        call_id=getattr(stream, "call_id", None),
    )


@traced(
    "chitchat_fallback",
    lambda u: {"answer_chars": len(u["answer"])},
    inputs=lambda s: {"attempts": s.get("chitchat_attempt", 0)},
)
async def chitchat_fallback(state: AgentState) -> dict[str, Any]:
    # 最后一轮可能已输出空白草稿，先 reset 再发兜底文本，保证客户端拼接结果与 response 一致。
    if int(state.get("chitchat_attempt", 0)) > 0:
        emit({"type": "reset"})
    _emit(CHITCHAT_FALLBACK)
    return {
        "answer": CHITCHAT_FALLBACK,
        "citations": [],
        "context": "",
        "evidence_sufficient": False,
        "validation_result": _validation(),
    }


@traced(
    "reply_fixed",
    lambda u: {"answer_chars": len(u["answer"])},
    inputs=lambda s: {"intent": s.get("intent", ""), "reason": s.get("fixed_reply", "")},
)
async def reply_fixed(state: AgentState) -> dict[str, Any]:
    reason = state.get("fixed_reply") or (
        "out_of_scope" if state.get("intent") == "out_of_scope" else "no_evidence"
    )
    if reason == "clarify":
        # 冲突 / 条件缺失时明确列出缺口并反问，不给确定答案。
        text = clarify_reply(state.get("evidence_audit") or {})
    else:
        text = (
            OUT_OF_SCOPE_REPLY
            if reason == "out_of_scope"
            else TOOL_UNAVAILABLE_REPLY
            if reason == "tool_unavailable"
            else NO_EVIDENCE_REPLY
        )
    _emit(text)
    return {
        "answer": text,
        "citations": [],
        "context": "",
        "evidence_sufficient": False,
        "validation_result": _validation(),
        "fixed_reply": reason,
    }
