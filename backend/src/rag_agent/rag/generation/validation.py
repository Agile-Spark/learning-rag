"""答案校验：规则检查，不再额外调用模型。

failing（issues）会触发重新生成。关键数量、单位、比较方向、否定、必要条件
与适用范围均按所引原文核对；warnings 只记录到轨迹里，不影响放行。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from rag_agent.rag.generation.prompts import is_refusal

_CITATION = re.compile(r"\[(\d{1,3})\]")
_LIST_NUMBER = re.compile(r"(?m)^\s*\d+[.、)）]\s*")
_ARTICLE_NO = re.compile(r"第\d+条")
_PAGE_NO = re.compile(r"第\d+页")
_CLAUSE = re.compile(r"[^。！？\n]+")
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？\n])")
_FULLWIDTH = str.maketrans("０１２３４５６７８９％．，", "0123456789%.,")
_NUMBER = r"\d+(?:\.\d+)?"

_AMOUNT_RE = re.compile(rf"({_NUMBER})(万元|元)")
_RATIO_RE = re.compile(rf"({_NUMBER})%|百分之({_NUMBER})")
_DAY_TYPE_RE = re.compile(rf"({_NUMBER})个?(工作日|自然日)")
_DURATION_RE = re.compile(rf"({_NUMBER})(个月|分钟|小时|日|天|月|周)")
_BARE_NUMBER_RE = re.compile(_NUMBER)

_UPPER_MARKERS = (
    "不得高于",
    "不高于",
    "不超过",
    "不得超过",
    "上限",
    "最多",
    "最高",
    "高于",
)
_LOWER_MARKERS = (
    "不得低于",
    "不低于",
    "下限",
    "最少",
    "最低",
    "低于",
)
_NEG_MARKERS = ("不可以", "不能", "不得", "禁止", "不可", "不许")
_POS_MARKERS = ("可以", "允许", "能够")
_APPROVAL_MARKERS = ("批准", "审批")
_UNAPPROVED_MARKERS = ("未经批准", "没有批准", "未批准", "未经审批", "没有审批", "未审批")
_GRANTED_APPROVAL_MARKERS = ("经批准", "经审批", "已批准", "已审批", "得到批准")
_REIMBURSE = "报销"

# 对象词长词优先；同组视为同一适用对象。
_OBJECT_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("住宿费", ("住宿费", "住宿")),
    ("市内交通", ("市内交通", "交通补贴")),
    ("试用期", ("试用期",)),
    ("公积金", ("公积金",)),
    ("加班工资", ("加班工资",)),
    ("请假", ("请假",)),
    ("年假", ("年假",)),
)


@dataclass(frozen=True)
class _Fact:
    kind: str
    value: float
    unit: str
    direction: str
    raw: str


def validate_answer(
    answer: str, citations: list[dict[str, Any]], context: str, *, require_citation: bool
) -> dict[str, Any]:
    """require_citation：基于检索资料作答时为 True（寒暄、拒答不要求引用）。"""
    del context  # 数量落地只对照声明引用原文，整段 context 不能顶替。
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

    ungrounded: list[str] = []
    if require_citation and valid:
        claim_issues, ungrounded = _check_claims(answer, citations, valid)
        issues.extend(claim_issues)
        if _ungrounded_clauses(answer, citations):
            issues.append("ungrounded_citation")

    issues = _dedupe(issues)
    result: dict[str, Any] = {
        "passed": not issues,
        "issues": issues,
        "warnings": warnings,
        "cited": valid,
    }
    if ungrounded:
        result["ungrounded_numbers"] = ungrounded
    return result


def _check_claims(
    answer: str, citations: list[dict[str, Any]], valid: list[int]
) -> tuple[list[str], list[str]]:
    issues: list[str] = []
    missing_values: set[str] = set()
    by_index = {int(item["index"]): str(item.get("text", "")) for item in citations}

    for claim, cite_ids in _iter_claims(answer, valid):
        support_ids = cite_ids or valid
        support = "".join(by_index.get(n, "") for n in support_ids)
        if not _has_key_content(claim) and not cite_ids:
            continue
        claim_issues, claim_missing = _check_one_claim(claim, support)
        issues.extend(claim_issues)
        missing_values.update(claim_missing)

    if missing_values:
        issues.append("ungrounded_numbers")
    return issues, sorted(missing_values, key=_number_sort_key)


def _iter_claims(answer: str, valid: list[int]) -> list[tuple[str, list[int]]]:
    claims: list[tuple[str, list[int]]] = []
    valid_set = set(valid)
    for sentence in _SENTENCE_SPLIT.split(answer):
        if not sentence.strip():
            continue
        sentence_cites = [n for n in _citation_ids(sentence) if n in valid_set]
        for part in re.split(r"[；;]", sentence):
            if not part.strip():
                continue
            part_cites = [n for n in _citation_ids(part) if n in valid_set]
            inherited = part_cites or sentence_cites
            claims.append((part, inherited))
    return claims


def _citation_ids(text: str) -> list[int]:
    return [int(n) for n in _CITATION.findall(text)]


def _has_key_content(claim: str) -> bool:
    prepared = _prepare(claim)
    if _extract_facts(prepared):
        return True
    if _polarity(prepared) or _direction(prepared):
        return True
    if any(marker in prepared for marker in _APPROVAL_MARKERS) or _REIMBURSE in prepared:
        return True
    return bool(_objects_in(prepared))


def _check_one_claim(claim: str, support: str) -> tuple[list[str], set[str]]:
    issues: list[str] = []
    missing: set[str] = set()
    claim_text = _prepare(claim)
    support_text = _prepare(support)
    if not claim_text:
        return issues, missing

    claim_facts = _extract_facts(claim_text)
    support_facts = _extract_facts(support_text)
    for fact in claim_facts:
        status = _align_fact(fact, support_facts)
        if status == "missing":
            missing.add(_format_number(fact.value))
        elif status == "mismatch":
            issues.append("unsupported_fact")

    if _is_negation_flip(claim_text, support_text):
        issues.append("negation_flip")
    if _is_missing_condition(claim_text, support_text):
        issues.append("missing_condition")
    if _is_scope_mismatch(claim_text, support_text):
        issues.append("scope_mismatch")
    return issues, missing


def _align_fact(fact: _Fact, support_facts: list[_Fact]) -> str:
    same_value = [item for item in support_facts if item.value == fact.value]
    if not same_value:
        return "missing"
    compatible = [item for item in same_value if _units_compatible(fact, item)]
    if not compatible:
        return "mismatch"
    if fact.direction:
        directed = [item for item in compatible if item.direction]
        if directed and all(item.direction != fact.direction for item in directed):
            return "mismatch"
    return "ok"


def _units_compatible(claim: _Fact, source: _Fact) -> bool:
    if claim.kind == "number":
        return True
    if source.kind == "number":
        return claim.kind == "number"
    return claim.kind == source.kind and claim.unit == source.unit


def _extract_facts(text: str) -> list[_Fact]:
    facts: list[_Fact] = []
    consumed = [False] * len(text)
    direction = _direction(text)

    def take(match: re.Match[str], kind: str, value: float, unit: str) -> None:
        start, end = match.span()
        if any(consumed[start:end]):
            return
        for i in range(start, end):
            consumed[i] = True
        facts.append(
            _Fact(
                kind=kind,
                value=value,
                unit=unit,
                direction=direction,
                raw=_format_number(value),
            )
        )

    for match in _AMOUNT_RE.finditer(text):
        take(match, "amount", float(match.group(1)), match.group(2))
    for match in _RATIO_RE.finditer(text):
        raw = match.group(1) or match.group(2)
        take(match, "ratio", float(raw), "%")
    for match in _DAY_TYPE_RE.finditer(text):
        take(match, "day_type", float(match.group(1)), match.group(2))
    for match in _DURATION_RE.finditer(text):
        take(match, "duration", float(match.group(1)), match.group(2))
    for match in _BARE_NUMBER_RE.finditer(text):
        start, end = match.span()
        if any(consumed[start:end]):
            continue
        take(match, "number", float(match.group(0)), "")
    return facts


def _direction(text: str) -> str:
    upper_at = _first_marker(text, _UPPER_MARKERS)
    lower_at = _first_marker(text, _LOWER_MARKERS)
    if upper_at is None and lower_at is None:
        return ""
    if lower_at is None or (upper_at is not None and upper_at < lower_at):
        return "upper"
    return "lower"


def _first_marker(text: str, markers: tuple[str, ...]) -> int | None:
    found: list[int] = []
    masked = text
    for marker in markers:
        idx = masked.find(marker)
        if idx >= 0:
            found.append(idx)
            masked = masked.replace(marker, " " * len(marker), 1)
    return min(found) if found else None


def _polarity(text: str) -> str:
    masked = text
    negated = False
    for marker in _NEG_MARKERS:
        if marker in masked:
            negated = True
            masked = masked.replace(marker, " " * len(marker))
    if negated:
        return "neg"
    for marker in _POS_MARKERS:
        if marker in masked:
            return "pos"
    return ""


def _is_negation_flip(claim: str, support: str) -> bool:
    if _polarity(support) != "neg" or _polarity(claim) != "pos":
        return False
    # 「未经批准不得报销」允许在保留「经批准」条件时改写成许可。
    if _requires_approval(support) and _has_granted_approval(claim):
        return False
    return True


def _has_granted_approval(text: str) -> bool:
    if any(marker in text for marker in _UNAPPROVED_MARKERS):
        return False
    return any(marker in text for marker in _GRANTED_APPROVAL_MARKERS)


def _is_missing_condition(claim: str, support: str) -> bool:
    if not _requires_approval(support):
        return False
    if not _grants_reimburse(claim):
        return False
    return not any(marker in claim for marker in _APPROVAL_MARKERS)


def _requires_approval(text: str) -> bool:
    has_approval = any(marker in text for marker in _APPROVAL_MARKERS)
    return has_approval and _REIMBURSE in text and _polarity(text) == "neg"


def _grants_reimburse(text: str) -> bool:
    return _polarity(text) == "pos" and _REIMBURSE in text


def _is_scope_mismatch(claim: str, support: str) -> bool:
    claim_objects = _objects_in(claim)
    if not claim_objects:
        return False
    support_objects = _objects_in(support)
    if not support_objects:
        return False
    return claim_objects.isdisjoint(support_objects)


def _objects_in(text: str) -> set[str]:
    found: set[str] = set()
    remaining = text
    aliases: list[tuple[str, str]] = []
    for canonical, names in _OBJECT_GROUPS:
        for name in names:
            aliases.append((name, canonical))
    aliases.sort(key=lambda item: len(item[0]), reverse=True)
    for name, canonical in aliases:
        if name in remaining:
            found.add(canonical)
            remaining = remaining.replace(name, " " * len(name))
    return found


def _prepare(text: str) -> str:
    stripped = _CITATION.sub("", text)
    stripped = _LIST_NUMBER.sub("", stripped)
    stripped = _ARTICLE_NO.sub("", stripped)
    stripped = _PAGE_NO.sub("", stripped)
    normalized = stripped.translate(_FULLWIDTH)
    normalized = normalized.replace(",", "").replace("，", "")
    return re.sub(r"\s+", "", normalized)


def _format_number(value: float) -> str:
    if value.is_integer():
        return str(int(value))
    return str(value)


def _number_sort_key(raw: str) -> tuple[int, float, str]:
    try:
        return (0, float(raw), raw)
    except ValueError:
        return (1, 0.0, raw)


def _dedupe(issues: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for issue in issues:
        if issue not in seen:
            seen.add(issue)
            ordered.append(issue)
    return ordered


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
