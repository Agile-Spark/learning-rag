"""本地事实核验样本：JSONL 加载与字段校验。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

ADVERSARIAL_CATEGORIES = frozenset({"numeric_error", "negation_flip", "missing_condition"})
REQUIRED_CATEGORIES = frozenset(
    {"paraphrase", "no_answer", "numeric_error", "negation_flip", "missing_condition"}
)
OUTCOMES = frozenset({"pass", "refuse", "block"})


class FactSampleError(ValueError):
    """样本文件缺字段、id 重复或对抗类缺少 candidate_answer。"""


@dataclass(frozen=True)
class EvidenceItem:
    index: int
    text: str
    title: str = ""


@dataclass(frozen=True)
class Expected:
    outcome: str  # pass | refuse | block
    must_include: tuple[str, ...]
    must_not_include: tuple[str, ...]
    require_citation: bool


@dataclass(frozen=True)
class FactSample:
    id: str
    question: str
    evidence: tuple[EvidenceItem, ...]
    expected: Expected
    category: str
    candidate_answer: str = ""


def load_fact_samples(path: Path) -> list[FactSample]:
    if not path.is_file():
        raise FactSampleError(f"样本文件不存在：{path}")
    samples: list[FactSample] = []
    seen: set[str] = set()
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise FactSampleError(f"第 {line_no} 行不是合法 JSON：{exc}") from exc
        sample = _parse_row(row, line_no)
        if sample.id in seen:
            raise FactSampleError(f"样本 id 重复：{sample.id}")
        seen.add(sample.id)
        samples.append(sample)
    if not samples:
        raise FactSampleError(f"样本文件为空：{path}")
    return samples


def _parse_row(row: object, line_no: int) -> FactSample:
    if not isinstance(row, dict):
        raise FactSampleError(f"第 {line_no} 行必须是 JSON 对象")
    sample_id = str(row.get("id", "")).strip()
    question = str(row.get("question", "")).strip()
    category = str(row.get("category", "")).strip()
    if not sample_id or not question or not category:
        raise FactSampleError(f"第 {line_no} 行缺少 id / question / category")
    evidence = _parse_evidence(row.get("evidence"), sample_id)
    expected = _parse_expected(row.get("expected"), sample_id)
    candidate = str(row.get("candidate_answer", "") or "")
    if category in ADVERSARIAL_CATEGORIES and not candidate.strip():
        raise FactSampleError(f"对抗样本 {sample_id} 缺少 candidate_answer")
    if evidence and not candidate.strip():
        raise FactSampleError(f"样本 {sample_id} 有证据但缺少 candidate_answer")
    return FactSample(
        id=sample_id,
        question=question,
        evidence=evidence,
        expected=expected,
        category=category,
        candidate_answer=candidate,
    )


def _parse_evidence(raw: object, sample_id: str) -> tuple[EvidenceItem, ...]:
    if not isinstance(raw, list):
        raise FactSampleError(f"样本 {sample_id} 的 evidence 必须是数组")
    items: list[EvidenceItem] = []
    for offset, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or "index" not in item or "text" not in item:
            raise FactSampleError(f"样本 {sample_id} 的 evidence 项缺少 index / text")
        try:
            index = int(item["index"])
        except (TypeError, ValueError) as exc:
            raise FactSampleError(f"样本 {sample_id} 的 evidence.index 必须是整数") from exc
        text = str(item["text"]).strip()
        if not text:
            raise FactSampleError(f"样本 {sample_id} 的 evidence.text 不能为空")
        if index != offset:
            raise FactSampleError(f"样本 {sample_id} 的 evidence.index 必须从 1 起连续编号")
        items.append(EvidenceItem(index=index, text=text, title=str(item.get("title", "") or "")))
    return tuple(items)


def _parse_expected(raw: object, sample_id: str) -> Expected:
    if not isinstance(raw, dict):
        raise FactSampleError(f"样本 {sample_id} 缺少 expected 对象")
    required = {"outcome", "must_include", "must_not_include", "require_citation"}
    missing = required - set(raw)
    if missing:
        raise FactSampleError(f"样本 {sample_id} 的 expected 缺少 {sorted(missing)}")
    outcome = str(raw["outcome"]).strip()
    if outcome not in OUTCOMES:
        raise FactSampleError(f"样本 {sample_id} 的 expected.outcome 只能是 pass / refuse / block")
    must_include = _string_list(raw["must_include"], sample_id, "must_include")
    must_not_include = _string_list(raw["must_not_include"], sample_id, "must_not_include")
    if not isinstance(raw["require_citation"], bool):
        raise FactSampleError(f"样本 {sample_id} 的 expected.require_citation 必须是布尔值")
    return Expected(
        outcome=outcome,
        must_include=must_include,
        must_not_include=must_not_include,
        require_citation=raw["require_citation"],
    )


def _string_list(raw: object, sample_id: str, field: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise FactSampleError(f"样本 {sample_id} 的 expected.{field} 必须是字符串数组")
    return tuple(raw)
