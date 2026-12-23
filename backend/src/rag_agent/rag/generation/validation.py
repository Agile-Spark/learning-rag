"""答案校验：规则检查，不再额外调用模型。

failing（issues）会触发重新生成；warnings 只记录到轨迹里，不影响放行。
"""

from __future__ import annotations

import re
from typing import Any

from rag_agent.rag.generation.prompts import is_refusal

_CITATION = re.compile(r"\[(\d{1,3})\]")
_LIST_NUMBER = re.compile(r"(?m)^\s*\d+[.、)）]\s*")
_NUMBER = re.compile(r"\d{2,}(?:\.\d+)?")
_CLAUSE = re.compile(r"[^。！？\n]+")


def validate_answer(
    answer: str, citations: list[dict[str, Any]], context: str, *, require_citation: bool
) -> dict[str, Any]:
    """require_citation：基于检索资料作答时为 True（寒暄、拒答不要求引用）。"""
    issues: list[str] = []
    warnings: list[str] = []
    text = answer.strip()
    if not text:
        issues.append("empty_answer")

    cited = sorted({int(n) for n in _CITATION.findall(answer)})
    valid = [n for n in cited if 1 <= n <= len(citations)]
    if any(n not in valid for n in cited):
        issues.append("invalid_citation")
    if require_citation and text and not valid and not is_refusal(text):
        issues.append("missing_citation")

    if require_citation and valid:
        stripped = _LIST_NUMBER.sub("", _CITATION.sub("", answer))
        haystack = context.replace(",", "").replace("，", "")
        ungrounded = sorted({n for n in _NUMBER.findall(stripped) if n not in haystack})
        if ungrounded:
            warnings.append("ungrounded_numbers")
        if _ungrounded_clauses(answer, citations):
            issues.append("ungrounded_citation")
            return {
                "passed": False,
                "issues": issues,
                "warnings": warnings,
                "cited": valid,
                "ungrounded_numbers": ungrounded,
            }
        if ungrounded:
            return {
                "passed": not issues,
                "issues": issues,
                "warnings": warnings,
                "cited": valid,
                "ungrounded_numbers": ungrounded,
            }
    return {"passed": not issues, "issues": issues, "warnings": warnings, "cited": valid}


def _ungrounded_clauses(answer: str, citations: list[dict[str, Any]]) -> bool:
    by_index = {int(item["index"]): str(item.get("text", "")) for item in citations}
    for clause in _CLAUSE.findall(answer):
        cited = [int(n) for n in _CITATION.findall(clause)]
        body = _CITATION.sub("", clause).strip()
        if not cited or len(body) < 8:
            continue
        sources = "".join(by_index.get(n, "") for n in cited)
        grams = [body[i : i + 4] for i in range(len(body) - 3)]
        if grams and not any(gram in sources for gram in grams):
            return True
    return False
