"""作答：assemble_context、generate_answer、validate_answer、quality_gate。"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.state import AgentState, history_of
from rag_agent.agent.tracing import emit, traced, with_usage
from rag_agent.rag.generation.context import assemble_context as build_context
from rag_agent.rag.generation.context import extractive_fallback
from rag_agent.rag.generation.prompts import FALLBACK_HEADER, build_qa_messages, is_pure_refusal
from rag_agent.rag.generation.risk import is_high_risk
from rag_agent.rag.generation.semantic_judge import run_semantic_judge
from rag_agent.rag.generation.validation import validate_answer as check_answer

MAX_GENERATION_RETRIES = 1
EMPTY_FALLBACK = "抱歉，我暂时无法回答这个问题，请换个说法再试。"
_ISSUE_HINTS = {
    "missing_citation": "回答必须用 [编号] 标注出处。",
    "invalid_citation": "引用编号必须对应参考资料里已有的编号。",
    "empty_answer": "回答不能为空。",
    "ungrounded_citation": "结论必须能被所引原文支持，不要张冠李戴。",
    "ungrounded_numbers": (
        "回答中的金额、比例、日期或期限必须能在所引原文中找到相同数值，"
        "其他条款里的数字不能作为依据。"
    ),
    "unsupported_fact": "金额单位、比例、工作日或自然日、上限或下限必须与所引原文一致。",
    "negation_flip": "不得把原文的禁止或否定改成可以或允许。",
    "missing_condition": "原文要求的批准等必要条件必须保留。",
    "scope_mismatch": "结论必须针对所引条款的适用对象，不要把其他制度的数量或许可套过来。",
    "semantic_contradiction": "所引原文与回答的关键结论矛盾，请按原文改正。",
    "semantic_insufficient": "所引原文不足以回答该问题，不要用无关条款作答。",
}


@traced(
    "assemble_context",
    lambda u: {"citations": len(u["citations"]), "context_chars": len(u["context"])},
    inputs=lambda s: {
        "need_retrieval": bool(s.get("need_retrieval")),
        "evidence_sufficient": bool(s.get("evidence_sufficient")),
        "hits": len(s.get("reranked_results", [])),
        "partial": bool(s.get("partial")),
    },
)
def assemble_context(state: AgentState) -> dict[str, Any]:
    if state.get("need_retrieval") and state.get("evidence_sufficient"):
        context, citations = build_context(state.get("reranked_results", []))
    else:
        context, citations = "", []
    return {"context": context, "citations": citations}


def _feedback(state: AgentState) -> str:
    issues = state.get("validation_result", {}).get("issues", [])
    return "".join(_ISSUE_HINTS.get(issue, "") for issue in issues)


def _coverage_note(state: AgentState) -> str:
    gaps = state.get("coverage_gaps") or []
    if not gaps and not state.get("partial"):
        return ""
    labels = "、".join(str(item) for item in gaps) if gaps else "部分条件"
    return f"以下取证未完成，回答时必须明确说明未覆盖：{labels}。"


def make_generate_answer(deps: AgentDeps):
    def summarize(update: dict[str, Any]) -> dict[str, Any]:
        return {"answer_chars": len(update["answer"]), "high_risk": bool(update.get("high_risk"))}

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
        high_risk = is_high_risk(state.get("question", ""), deps.settings.high_risk_keywords)
        if state.get("retry_count", 0):
            emit({"type": "reset"})
        history = history_of(state)
        note = _coverage_note(state)
        feedback = _feedback(state)
        if note:
            feedback = f"{feedback}{note}"
        messages = build_qa_messages(
            state.get("question", ""), history, state.get("context", ""), feedback
        )
        parts: list[str] = []
        stream = deps.chat.stream(messages, temperature=0.1)
        for delta in stream:
            parts.append(delta)
            if not high_risk:
                emit({"type": "token", "text": delta})
        return with_usage(
            {"answer": "".join(parts), "high_risk": high_risk},
            model=stream.model,
            usage=stream.usage,
            estimated=stream.estimated,
        )

    return generate


def _validate_summary(update: dict[str, Any]) -> dict[str, Any]:
    validation = update["validation_result"]
    summary = {
        "passed": validation["passed"],
        "issues": validation["issues"],
        "warnings": validation["warnings"],
    }
    if "semantic_verdict" in validation:
        summary["semantic_verdict"] = validation["semantic_verdict"]
    return summary


def make_validate_answer(deps: AgentDeps):
    @traced(
        "validate_answer",
        _validate_summary,
        inputs=lambda s: {
            "answer_chars": len(s.get("answer", "")),
            "citations": len(s.get("citations", [])),
        },
    )
    def validate_answer(state: AgentState) -> dict[str, Any]:
        result = check_answer(
            state.get("answer", ""),
            state.get("citations", []),
            state.get("context", ""),
            require_citation=True,
        )
        if not result["passed"]:
            return {"validation_result": result}
        if not state.get("high_risk"):
            return {"validation_result": result}
        answer = state.get("answer", "")
        if is_pure_refusal(answer):
            return {"validation_result": result}
        outcome = run_semantic_judge(
            deps.judge_chat or deps.chat,
            question=state.get("question", ""),
            answer=answer,
            citations=state.get("citations", []),
            cited=list(result.get("cited") or []),
            timeout=deps.settings.judge_timeout_seconds,
        )
        if outcome.status == "supported":
            return {"validation_result": {**result, "semantic_verdict": "supported"}}
        if outcome.status == "contradicted":
            return {
                "validation_result": {
                    **result,
                    "passed": False,
                    "issues": [*result.get("issues", []), "semantic_contradiction"],
                    "semantic_verdict": "contradicted",
                }
            }
        if outcome.status == "insufficient":
            return {
                "validation_result": {
                    **result,
                    "passed": False,
                    "issues": [*result.get("issues", []), "semantic_insufficient"],
                    "semantic_verdict": "insufficient",
                }
            }
        return {
            "validation_result": {
                **result,
                "passed": False,
                "issues": [*result.get("issues", []), "semantic_unavailable"],
                "judge_unavailable": True,
                "semantic_verdict": "unavailable",
            }
        }

    return validate_answer


def _fallback_citations(state: AgentState) -> list[dict[str, Any]]:
    citations = state.get("citations", [])
    if not state.get("high_risk"):
        return citations
    # 高风险兜底只列候选实际引用的有效条文，避免把无关条款（如其他制度的数字）当成依据；
    # 候选没有有效引用时仍列出全部检索原文。
    cited = set()
    for raw in state.get("validation_result", {}).get("cited") or []:
        try:
            cited.add(int(raw))
        except (TypeError, ValueError):
            continue
    picked = [item for item in citations if item.get("index") in cited]
    return picked or citations


def _fallback_update(state: AgentState, retry: int) -> dict[str, Any]:
    all_citations = state.get("citations", [])
    citations = _fallback_citations(state)
    answer = extractive_fallback(citations, FALLBACK_HEADER) if citations else EMPTY_FALLBACK
    emit({"type": "reset"})
    emit({"type": "token", "text": answer})
    # 兜底正文沿用 state.citations 的原始编号，二次校验必须对照完整列表，
    # 否则只引 [2] / [1][3] 时会被误判为 invalid_citation，引用列表被清空。
    fallback_check = check_answer(
        answer, all_citations, state.get("context", ""), require_citation=False
    )
    return {
        "next_action": "fallback",
        "retry_count": retry,
        "answer": answer,
        "validation_result": {**fallback_check, "fallback": True},
    }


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
    validation = state.get("validation_result", {})
    if validation.get("passed"):
        if state.get("high_risk"):
            emit({"type": "token", "text": state.get("answer", "")})
        return {"next_action": "finish", "retry_count": retry}
    if validation.get("judge_unavailable"):
        return _fallback_update(state, retry)
    if retry < MAX_GENERATION_RETRIES:
        return {"next_action": "regenerate", "retry_count": retry + 1}
    return _fallback_update(state, retry)
