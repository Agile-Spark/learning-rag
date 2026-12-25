"""不调用模型的规则评估：交付类型、有没有引用、答案校验是否通过。

`answered` 只把真正的回答记为 1。标准拒答、抽取式兜底与空回复都不算成功回答，
分别由 `refused` / `clarified` 与非 0 的交付类型计量，避免把「拒答」混进回答率。
"""

from __future__ import annotations

from typing import Any

from rag_agent.agent.nodes.answer import EMPTY_FALLBACK
from rag_agent.evaluation.scores import Score
from rag_agent.rag.generation.prompts import FALLBACK_HEADER, is_refusal

DELIVERY_ANSWER = "answer"
DELIVERY_REFUSAL = "refusal"
DELIVERY_CLARIFICATION = "clarification"
DELIVERY_FALLBACK = "fallback"
DELIVERY_EMPTY = "empty"
DELIVERY_ERROR = "error"

# 主动澄清的识别词：没有生产专用分支（QA-06 未实现），先按「请补充/请说明」类问句计量。
_CLARIFICATION_MARKERS = (
    "请补充",
    "请说明",
    "请确认",
    "请问",
    "需要您提供",
    "请您提供",
    "具体是哪",
)


def delivery_kind(answer: str, error: str = "") -> str:
    """把一次问答的最终交付归类，供回答率、拒答率与澄清率分别统计。"""
    if error:
        return DELIVERY_ERROR
    text = answer.strip()
    if not text:
        return DELIVERY_EMPTY
    if is_refusal(text) or text == EMPTY_FALLBACK:
        return DELIVERY_REFUSAL
    if text.startswith(FALLBACK_HEADER):
        return DELIVERY_FALLBACK
    if any(marker in text for marker in _CLARIFICATION_MARKERS) and ("？" in text or "?" in text):
        return DELIVERY_CLARIFICATION
    return DELIVERY_ANSWER


def answered(answer: str, error: str = "") -> Score:
    kind = delivery_kind(answer, error)
    ok = kind == DELIVERY_ANSWER
    comment = error or ("" if ok else kind)
    return Score("answered", float(int(ok)), comment)


def refused(answer: str, error: str = "") -> Score:
    kind = delivery_kind(answer, error)
    ok = kind == DELIVERY_REFUSAL
    return Score("refused", float(int(ok)), "" if ok else kind)


def clarified(answer: str, error: str = "") -> Score:
    kind = delivery_kind(answer, error)
    ok = kind == DELIVERY_CLARIFICATION
    return Score("clarified", float(int(ok)), "" if ok else kind)


def has_citation(citations: list[Any] | None) -> Score:
    return Score("has_citation", float(int(bool(citations))))


def validation_passed(validation: dict[str, Any] | None) -> Score:
    data = validation or {}
    ok = bool(data.get("passed")) and not data.get("fallback")
    return Score("validation_passed", float(int(ok)), str(data.get("issues", "")))
