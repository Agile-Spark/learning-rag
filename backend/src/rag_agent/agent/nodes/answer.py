"""作答：assemble_context、generate_answer、validate_answer、quality_gate。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.state import AgentState, history_of
from rag_agent.agent.tracing import emit, traced, with_usage
from rag_agent.rag.generation.context import assemble_context as build_context
from rag_agent.rag.generation.context import extractive_fallback
from rag_agent.rag.generation.prompts import (
    FALLBACK_HEADER,
    NO_EVIDENCE_REPLY,
    OUT_OF_SCOPE_REPLY,
    build_chitchat_messages,
    build_qa_messages,
)
from rag_agent.rag.generation.validation import validate_answer as check_answer

MAX_GENERATION_RETRIES = 1
EMPTY_FALLBACK = "抱歉，我暂时无法回答这个问题，请换个说法再试。"
_FIXED_REPLIES = (NO_EVIDENCE_REPLY, OUT_OF_SCOPE_REPLY)
_ISSUE_HINTS = {
    "missing_citation": "回答必须用 [编号] 标注出处。",
    "invalid_citation": "引用编号必须对应参考资料里已有的编号。",
    "empty_answer": "回答不能为空。",
}


@traced(
    "assemble_context",
    lambda u: {"citations": len(u["citations"]), "context_chars": len(u["context"])},
    inputs=lambda s: {
        "need_retrieval": bool(s.get("need_retrieval")),
        "evidence_sufficient": bool(s.get("evidence_sufficient")),
        "hits": len(s.get("reranked_results", [])),
    },
)
def assemble_context(state: AgentState) -> dict[str, Any]:
    if state.get("need_retrieval") and state.get("evidence_sufficient"):
        context, citations = build_context(state.get("reranked_results", []))
    else:
        context, citations = "", []
    return {"context": context, "citations": citations}


def _emit_fixed(text: str) -> str:
    emit({"type": "token", "text": text})
    return text


def _feedback(state: AgentState) -> str:
    issues = state.get("validation_result", {}).get("issues", [])
    return "".join(_ISSUE_HINTS.get(issue, "") for issue in issues)


def make_generate_answer(deps: AgentDeps):
    def summarize(update: dict[str, Any]) -> dict[str, Any]:
        return {"answer_chars": len(update["answer"])}

    @traced(
        "generate_answer",
        summarize,
        inputs=lambda s: {
            "question": s.get("question", ""),
            "context_chars": len(s.get("context", "")),
            "retry": s.get("retry_count", 0),
        },
    )
    def generate(state: AgentState) -> dict[str, Any]:
        if state.get("retry_count", 0):
            emit({"type": "reset"})  # 重新生成：让前端清掉上一版草稿
        intent = state.get("intent", "knowledge_qa")
        need = state.get("need_retrieval", False)
        if intent == "out_of_scope":
            return {"answer": _emit_fixed(OUT_OF_SCOPE_REPLY)}
        if need and not state.get("evidence_sufficient"):
            return {"answer": _emit_fixed(NO_EVIDENCE_REPLY)}
        history = history_of(state)
        if need:
            messages = build_qa_messages(
                state.get("question", ""), history, state.get("context", ""), _feedback(state)
            )
        else:
            messages = build_chitchat_messages(state.get("question", ""), history)
        parts: list[str] = []
        stream = deps.chat.stream(messages, temperature=0.1)
        for delta in stream:
            parts.append(delta)
            emit({"type": "token", "text": delta})
        return with_usage(
            {"answer": "".join(parts)},
            model=stream.model,
            usage=stream.usage,
            estimated=stream.estimated,
        )

    return generate


@traced(
    "validate_answer",
    lambda u: {
        "passed": u["validation_result"]["passed"],
        "issues": u["validation_result"]["issues"],
        "warnings": u["validation_result"]["warnings"],
    },
    inputs=lambda s: {
        "answer_chars": len(s.get("answer", "")),
        "citations": len(s.get("citations", [])),
    },
)
def validate_answer(state: AgentState) -> dict[str, Any]:
    answer = state.get("answer", "")
    require_citation = (
        bool(state.get("need_retrieval"))
        and bool(state.get("evidence_sufficient"))
        and answer not in _FIXED_REPLIES
    )
    result = check_answer(
        answer,
        state.get("citations", []),
        state.get("context", ""),
        require_citation=require_citation,
    )
    return {"validation_result": result}


@traced(
    "quality_gate",
    lambda u: {"next_action": u["next_action"], "retry_count": u["retry_count"]},
    inputs=lambda s: {
        "passed": bool(s.get("validation_result", {}).get("passed")),
        "retry_count": s.get("retry_count", 0),
    },
)
def quality_gate(state: AgentState) -> dict[str, Any]:
    retry = state.get("retry_count", 0)
    if state.get("validation_result", {}).get("passed"):
        return {"next_action": "finish", "retry_count": retry}
    if retry < MAX_GENERATION_RETRIES:
        return {"next_action": "regenerate", "retry_count": retry + 1}
    # 重试后仍不合格：不再冒险输出模型的回答，改为直接列出相关条文原文
    citations = state.get("citations", [])
    answer = extractive_fallback(citations, FALLBACK_HEADER) if citations else EMPTY_FALLBACK
    emit({"type": "reset"})
    emit({"type": "token", "text": answer})
    fallback_check = check_answer(
        answer, citations, state.get("context", ""), require_citation=False
    )
    return {
        "next_action": "fallback",
        "retry_count": retry,
        "answer": answer,
        "validation_result": {**fallback_check, "fallback": True},
    }
