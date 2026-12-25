"""旁路回复：寒暄、超范围、证据不足。不进入引用强校验。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.evidence_audit import clarify_reply
from rag_agent.agent.planning.types import CHITCHAT_FALLBACK, MAX_CHITCHAT_TRIES
from rag_agent.agent.state import AgentState, history_of
from rag_agent.agent.tracing import emit, traced, with_usage
from rag_agent.rag.generation.prompts import (
    NO_EVIDENCE_REPLY,
    OUT_OF_SCOPE_REPLY,
    build_chitchat_messages,
)


def _emit(text: str) -> None:
    emit({"type": "token", "text": text})


def make_reply_chitchat(deps: AgentDeps):
    @traced(
        "reply_chitchat",
        lambda u: {"answer_chars": len(u["answer"]), "fallback": u.get("chitchat_fallback", False)},
        inputs=lambda s: {"question": s.get("question", "")},
    )
    def reply_chitchat(state: AgentState) -> dict[str, Any]:
        history = history_of(state)
        messages = build_chitchat_messages(state.get("question", ""), history)
        last_usage = None
        answer = ""
        for attempt in range(MAX_CHITCHAT_TRIES):
            if attempt:
                emit({"type": "reset"})
            parts: list[str] = []
            stream = deps.chat.stream(messages, temperature=0.1)
            for delta in stream:
                parts.append(delta)
                emit({"type": "token", "text": delta})
            answer = "".join(parts).strip()
            last_usage = stream
            if answer:
                return with_usage(
                    {
                        "answer": answer,
                        "citations": [],
                        "context": "",
                        "evidence_sufficient": False,
                        "validation_result": {
                            "passed": True,
                            "issues": [],
                            "warnings": [],
                            "cited": [],
                        },
                        "chitchat_fallback": False,
                    },
                    model=stream.model,
                    usage=stream.usage,
                    estimated=stream.estimated,
                )
        _emit(CHITCHAT_FALLBACK)
        update = {
            "answer": CHITCHAT_FALLBACK,
            "citations": [],
            "context": "",
            "evidence_sufficient": False,
            "validation_result": {"passed": True, "issues": [], "warnings": [], "cited": []},
            "chitchat_fallback": True,
        }
        if last_usage is None:
            return update
        return with_usage(
            update,
            model=last_usage.model,
            usage=last_usage.usage,
            estimated=last_usage.estimated,
        )

    return reply_chitchat


@traced(
    "reply_fixed",
    lambda u: {"answer_chars": len(u["answer"])},
    inputs=lambda s: {"intent": s.get("intent", ""), "reason": s.get("fixed_reply", "")},
)
def reply_fixed(state: AgentState) -> dict[str, Any]:
    reason = state.get("fixed_reply") or (
        "out_of_scope" if state.get("intent") == "out_of_scope" else "no_evidence"
    )
    if reason == "clarify":
        # 冲突 / 条件缺失时明确列出缺口并反问，不给确定答案。
        text = clarify_reply(state.get("evidence_audit") or {})
    else:
        text = OUT_OF_SCOPE_REPLY if reason == "out_of_scope" else NO_EVIDENCE_REPLY
    _emit(text)
    return {
        "answer": text,
        "citations": [],
        "context": "",
        "evidence_sufficient": False,
        "validation_result": {"passed": True, "issues": [], "warnings": [], "cited": []},
        "fixed_reply": reason,
    }
