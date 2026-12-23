"""不调用模型的规则评估：有没有回答、有没有引用、答案校验是否通过。"""

from __future__ import annotations

from typing import Any

from rag_agent.evaluation.scores import Score


def answered(answer: str, error: str = "") -> Score:
    ok = bool(answer.strip()) and not error
    return Score("answered", float(int(ok)), error)


def has_citation(citations: list[Any] | None) -> Score:
    return Score("has_citation", float(int(bool(citations))))


def validation_passed(validation: dict[str, Any] | None) -> Score:
    data = validation or {}
    ok = bool(data.get("passed")) and not data.get("fallback")
    return Score("validation_passed", float(int(ok)), str(data.get("issues", "")))
