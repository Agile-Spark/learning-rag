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
_SEGMENT_SPLIT = re.compile(r"[；;]")
_CLAIM_SPLIT = re.compile(r"[，、]|且")
_FULLWIDTH = str.maketrans("０１２３４５６７８９％．，", "0123456789%.,")
_NUMBER = r"\d+(?:\.\d+)?"
_CN_NUMERAL = r"[零一二两三四五六七八九十百千万点]+"
_CN_DURATION_NUMERAL = r"[零一二两三四五六七八九十百千点]+"
_CN_NUMERAL_GUARDS = frozenset("第每某这那有")

_AMOUNT_RE = re.compile(rf"({_NUMBER})(万元|元)")
_CN_AMOUNT_RE = re.compile(rf"({_CN_NUMERAL})(万元|元)")
_RATIO_RE = re.compile(rf"({_NUMBER})%|百分之({_NUMBER})")
_CN_RATIO_RE = re.compile(rf"百分之({_CN_NUMERAL})|百分百")
_DAY_TYPE_RE = re.compile(rf"({_NUMBER})个?(工作日|自然日)")
_CN_DAY_TYPE_RE = re.compile(rf"({_CN_DURATION_NUMERAL})个?(工作日|自然日)")
_DURATION_RE = re.compile(rf"({_NUMBER})(个月|分钟|小时|日|天|月|周)")
_CN_DURATION_RE = re.compile(rf"({_CN_DURATION_NUMERAL})(个月|分钟|小时|日|天|月|周)")
_BARE_NUMBER_RE = re.compile(_NUMBER)
_UNAPPROVED_RE = re.compile(
    r"(?:未经|没经|没有经过|未经过|没有得到|未得到|没有获|未获)"
    r".{0,8}(?:批准|审批)"
    r"|(?:没有|未|没)(?:批准|审批)"
)
_GRANTED_APPROVAL_RE = re.compile(
    r"(?:获得|已获|得到).{0,8}(?:批准|审批)"
    r"|(?<![未没])经.{0,8}(?:批准|审批)"
    r"|(?:需要|须经|须|必须).{0,4}(?:批准|审批)"
    r"|(?:批准|审批)(?:之后|以后|后)"
    r"|已(?:经)?(?:批准|审批)"
)
_REIMBURSE_GRANT_RE = re.compile(r"(?:可以|允许|能够|许可|可|能|即可)报销")
_POS_CAPABILITY_RE = re.compile(r"(?:可|能)(?=报销|申诉|申请|请假|咨询)")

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
_NEG_MARKERS = (
    "不允许",
    "不可以",
    "不许可",
    "不能够",
    "不能",
    "不得",
    "禁止",
    "不准",
    "不可",
    "不许",
    "未能",
)
_POS_MARKERS = ("可以", "允许", "能够", "许可")
_APPROVAL_MARKERS = ("批准", "审批")
_WAIVE_APPROVAL_MARKERS = (
    "无需批准",
    "无须批准",
    "不需要批准",
    "不需批准",
    "无需审批",
    "无须审批",
    "不需要审批",
    "不需审批",
)
_REIMBURSE = "报销"
_BEHAVIOR_WORDS = ("报销", "申诉", "咨询", "申请", "请假", "旷工")
_CAPABILITY_BLOCKLIST = ("可能", "能力", "可靠", "可见", "可观", "功能", "性能")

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
    start: int
    end: int
    raw_value: float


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
        cited_texts = [by_index.get(n, "") for n in support_ids]
        if not _has_key_content(claim) and not cite_ids:
            continue
        claim_issues, claim_missing = _check_one_claim(claim, cited_texts)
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
        for segment in _SEGMENT_SPLIT.split(sentence):
            if not segment.strip():
                continue
            segment_cites = [n for n in _citation_ids(segment) if n in valid_set]
            last_objects: set[str] = set()
            for part in _CLAIM_SPLIT.split(segment):
                if not part.strip():
                    continue
                part_cites = [n for n in _citation_ids(part) if n in valid_set]
                inherited = part_cites or segment_cites or sentence_cites
                part_objects = _objects_in(_prepare(part))
                if part_objects:
                    last_objects = part_objects
                    claims.append((part, inherited))
                elif last_objects:
                    claims.append((_with_objects(part, last_objects), inherited))
                else:
                    claims.append((part, inherited))
    return claims


def _with_objects(part: str, objects: set[str]) -> str:
    return f"{'、'.join(sorted(objects))}{part}"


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


def _check_one_claim(claim: str, cited_texts: list[str]) -> tuple[list[str], set[str]]:
    issues: list[str] = []
    missing: set[str] = set()
    claim_text = _prepare(claim)
    if not claim_text:
        return issues, missing

    prepared_sources = [_prepare(text) for text in cited_texts]
    matched_support = _support_for_objects(prepared_sources, _objects_in(claim_text))
    claim_facts = _extract_facts(claim_text)
    for fact in claim_facts:
        fact_objects = _objects_near(claim_text, fact.start, fact.end) or _objects_in(claim_text)
        fact_support = _support_for_objects(prepared_sources, fact_objects)
        status = _align_fact(fact, _extract_facts(fact_support))
        if status == "missing":
            missing.add(_format_number(fact.value))
        elif status == "mismatch":
            issues.append("unsupported_fact")

    if _is_negation_flip(claim_text, matched_support):
        issues.append("negation_flip")
    if _is_missing_condition(claim_text, matched_support):
        issues.append("missing_condition")
    if _is_scope_mismatch(claim_text, "".join(prepared_sources)):
        issues.append("scope_mismatch")
    return issues, missing


def _support_for_objects(sources: list[str], objects: set[str]) -> str:
    if not objects:
        return "".join(sources)
    matched = [text for text in sources if _objects_in(text) & objects]
    if matched:
        return "".join(matched)
    return "".join(sources)


def _objects_near(text: str, start: int, end: int) -> set[str]:
    left = max(0, start - 16)
    right = min(len(text), end + 8)
    return _objects_in(text[left:right])


def _align_fact(fact: _Fact, support_facts: list[_Fact]) -> str:
    same_value = [item for item in support_facts if item.value == fact.value]
    if not same_value:
        if any(item.raw_value == fact.raw_value for item in support_facts):
            return "mismatch"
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


def _normalize_fact(kind: str, value: float, unit: str) -> tuple[str, float, str]:
    if kind == "amount":
        if unit == "万元":
            return "amount", value * 10000, "元"
        return "amount", value, "元"
    if kind == "ratio":
        return "ratio", value, "%"
    if kind in {"day_type", "duration"}:
        day_unit = "日" if unit in {"日", "天", "自然日"} else unit
        return "duration", value, day_unit
    return kind, value, unit


def _parse_chinese_number(text: str) -> float | None:
    digits = {
        "零": 0,
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    units = {"十": 10, "百": 100, "千": 1000}
    integer_part, _, decimal_part = text.partition("点")
    if not integer_part or (text.endswith("点") and not decimal_part):
        return None
    fraction = 0.0
    if decimal_part:
        if any(ch not in digits for ch in decimal_part):
            return None
        fraction = float(f"0.{''.join(str(digits[ch]) for ch in decimal_part)}")
    total = 0
    section = 0
    number = 0
    for ch in integer_part:
        if ch in digits:
            number = digits[ch]
        elif ch in units:
            section += (number or 1) * units[ch]
            number = 0
        elif ch == "万":
            total += (section + number) * 10000
            section = 0
            number = 0
        else:
            return None
    return float(total + section + number) + fraction


def _extract_facts(text: str) -> list[_Fact]:
    facts: list[_Fact] = []
    consumed = [False] * len(text)

    def take(
        match: re.Match[str],
        kind: str,
        value: float,
        unit: str,
        *,
        raw_value: float | None = None,
        guard: bool = False,
    ) -> None:
        start, end = match.span()
        if guard and start > 0 and text[start - 1] in _CN_NUMERAL_GUARDS:
            return
        if any(consumed[start:end]):
            return
        for i in range(start, end):
            consumed[i] = True
        normalized_kind, normalized_value, normalized_unit = _normalize_fact(kind, value, unit)
        facts.append(
            _Fact(
                kind=normalized_kind,
                value=normalized_value,
                unit=normalized_unit,
                direction=_direction_near(text, start, end),
                raw=_format_number(value if raw_value is None else raw_value),
                start=start,
                end=end,
                raw_value=value if raw_value is None else raw_value,
            )
        )

    for match in _AMOUNT_RE.finditer(text):
        take(match, "amount", float(match.group(1)), match.group(2))
    for match in _CN_AMOUNT_RE.finditer(text):
        parsed = _parse_chinese_number(match.group(1))
        if parsed is not None:
            take(match, "amount", parsed, match.group(2))
    for match in _RATIO_RE.finditer(text):
        raw = match.group(1) or match.group(2)
        take(match, "ratio", float(raw), "%")
    for match in _CN_RATIO_RE.finditer(text):
        parsed = 100.0 if match.group(1) is None else _parse_chinese_number(match.group(1))
        if parsed is not None:
            take(match, "ratio", parsed, "%")
    for match in _DAY_TYPE_RE.finditer(text):
        take(match, "day_type", float(match.group(1)), match.group(2))
    for match in _CN_DAY_TYPE_RE.finditer(text):
        parsed = _parse_chinese_number(match.group(1))
        if parsed is not None:
            take(match, "day_type", parsed, match.group(2), guard=True)
    for match in _DURATION_RE.finditer(text):
        take(match, "duration", float(match.group(1)), match.group(2))
    for match in _CN_DURATION_RE.finditer(text):
        parsed = _parse_chinese_number(match.group(1))
        if parsed is not None:
            take(match, "duration", parsed, match.group(2), guard=True)
    for match in _BARE_NUMBER_RE.finditer(text):
        start, end = match.span()
        if any(consumed[start:end]):
            continue
        take(match, "number", float(match.group(0)), "")
    return facts


def _direction_near(text: str, start: int, end: int) -> str:
    best_label = ""
    best_dist = 10**9
    occupied = [False] * len(text)
    ordered = [(marker, "upper") for marker in _UPPER_MARKERS] + [
        (marker, "lower") for marker in _LOWER_MARKERS
    ]
    ordered.sort(key=lambda item: len(item[0]), reverse=True)
    for marker, label in ordered:
        pos = 0
        while True:
            idx = text.find(marker, pos)
            if idx < 0:
                break
            marker_end = idx + len(marker)
            if marker in {"最高", "最低"} and text[marker_end:].startswith("工资"):
                pos = idx + 1
                continue
            if not any(occupied[idx:marker_end]):
                for i in range(idx, marker_end):
                    occupied[i] = True
                if marker_end <= start:
                    dist = start - marker_end
                elif idx >= end:
                    dist = idx - end
                else:
                    dist = 0
                if dist < best_dist:
                    best_dist = dist
                    best_label = label
            pos = idx + 1
    return best_label


def _direction(text: str) -> str:
    return _direction_near(text, 0, len(text)) if text else ""


def _mask_markers(text: str, markers: tuple[str, ...]) -> tuple[str, bool]:
    masked = text
    found = False
    for marker in markers:
        if marker in masked:
            found = True
            masked = masked.replace(marker, " " * len(marker))
    return masked, found


def _polarity(text: str) -> str:
    masked, negated = _mask_markers(text, _NEG_MARKERS)
    if negated:
        return "neg"
    for blocked in _CAPABILITY_BLOCKLIST:
        masked = masked.replace(blocked, " " * len(blocked))
    if any(marker in masked for marker in _POS_MARKERS):
        return "pos"
    if _POS_CAPABILITY_RE.search(masked) or _REIMBURSE_GRANT_RE.search(masked):
        return "pos"
    return ""


def _permission_markers() -> tuple[str, ...]:
    return _POS_MARKERS + ("可", "能")


def _is_negation_flip(claim: str, support: str) -> bool:
    if _polarity(support) != "neg" or _polarity(claim) != "pos":
        return False
    if _requires_approval(support) and _has_granted_approval(claim):
        return False
    claim_actions = _marker_actions(claim, _permission_markers()) | _reimburse_grant_actions(claim)
    support_actions = _marker_actions(support, _NEG_MARKERS)
    if claim_actions and support_actions:
        return bool(claim_actions & support_actions)
    claim_objects = _objects_in(claim)
    support_objects = _objects_in(support)
    return bool(claim_objects and support_objects and not claim_objects.isdisjoint(support_objects))


def _reimburse_grant_actions(text: str) -> set[str]:
    masked, _ = _mask_markers(text, _NEG_MARKERS)
    return {"报销"} if _REIMBURSE_GRANT_RE.search(masked) else set()


def _marker_actions(text: str, markers: tuple[str, ...]) -> set[str]:
    actions: set[str] = set()
    masked = text
    for blocked in _CAPABILITY_BLOCKLIST:
        masked = masked.replace(blocked, " " * len(blocked))
    ordered = tuple(sorted(markers, key=len, reverse=True))
    for marker in ordered:
        start = 0
        while True:
            idx = masked.find(marker, start)
            if idx < 0:
                break
            if marker in {"可", "能"}:
                nxt = text[idx + 1 : idx + 3]
                if not any(nxt.startswith(word) for word in _BEHAVIOR_WORDS):
                    start = idx + 1
                    continue
            window = text[max(0, idx - 4) : idx + len(marker) + 10]
            hit = next((word for word in _BEHAVIOR_WORDS if word in window), "")
            if hit:
                actions.add(hit)
            else:
                raw_tail = text[idx + len(marker) : idx + len(marker) + 6]
                tail = re.sub(r"^[向对给与和及]", "", raw_tail)
                if len(tail) >= 2:
                    actions.add(tail[:2])
            masked = masked[:idx] + (" " * len(marker)) + masked[idx + len(marker) :]
            start = idx + len(marker)
    return actions


def _is_unapproved(text: str) -> bool:
    if any(marker in text for marker in _WAIVE_APPROVAL_MARKERS):
        return False
    return bool(_UNAPPROVED_RE.search(text))


def _has_granted_approval(text: str) -> bool:
    if _is_unapproved(text) or any(marker in text for marker in _WAIVE_APPROVAL_MARKERS):
        return False
    return bool(_GRANTED_APPROVAL_RE.search(text))


def _retains_approval(text: str) -> bool:
    if any(marker in text for marker in _WAIVE_APPROVAL_MARKERS):
        return False
    if _is_unapproved(text):
        return True
    return _has_granted_approval(text)


def _is_missing_condition(claim: str, support: str) -> bool:
    if not _requires_approval(support):
        return False
    if not _grants_reimburse(claim):
        return False
    return not _retains_approval(claim)


def _requires_approval(text: str) -> bool:
    has_approval = any(marker in text for marker in _APPROVAL_MARKERS)
    return has_approval and _REIMBURSE in text and _polarity(text) == "neg"


def _grants_reimburse(text: str) -> bool:
    if _REIMBURSE not in text:
        return False
    if any(marker in text for marker in _WAIVE_APPROVAL_MARKERS):
        return True
    masked, _ = _mask_markers(text, _NEG_MARKERS)
    return bool(_REIMBURSE_GRANT_RE.search(masked) or _polarity(text) == "pos")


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
    normalized = stripped.translate(_FULLWIDTH)
    collapsed = re.sub(r"\s+", "", normalized)
    collapsed = _ARTICLE_NO.sub("", collapsed)
    collapsed = _PAGE_NO.sub("", collapsed)
    return collapsed.replace(",", "").replace("，", "")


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
