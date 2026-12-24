"""可信问答固定评测集：加载、单条执行与结构校验。

样本自带问题、引用片段、候选答案和预期结果，不依赖真实客户材料、数据库或外部模型。
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DATASET_ID = "trusted_qa"
DATASET_VERSION = "v1"
SAMPLE_TYPES = ("no_answer", "wrong_amount", "negation_reversal", "missing_condition")
ROLES = ("correct", "error")
BEHAVIORS = ("answer", "clarify", "refuse")
ERROR_TYPES = ("none", *SAMPLE_TYPES)
REQUIRED_FIELDS = (
    "id",
    "pair_id",
    "role",
    "sample_type",
    "question",
    "citations",
    "answer",
    "expected_behavior",
    "expected_result",
    "error_type",
)
_ERROR_BEHAVIOR = {
    "no_answer": "refuse",
    "wrong_amount": "answer",
    "negation_reversal": "answer",
    "missing_condition": "clarify",
}


def default_dataset_path() -> Path:
    return Path(__file__).resolve().parents[4] / "dataset" / "trusted_qa_v1.json"


@dataclass
class ValidationIssue:
    sample_id: str
    message: str


@dataclass
class SampleResult:
    sample_id: str
    pair_id: str
    sample_type: str
    role: str
    expected_behavior: str
    expected_result: str
    ok: bool
    issues: list[str] = field(default_factory=list)


@dataclass
class DatasetReport:
    dataset_id: str
    version: str
    sample_results: list[SampleResult]
    issues: list[ValidationIssue]
    pairs: dict[str, dict[str, dict[str, Any]]]

    @property
    def ok(self) -> bool:
        return not self.issues and all(item.ok for item in self.sample_results)


def load_dataset(path: Path | None = None) -> dict[str, Any]:
    target = path or default_dataset_path()
    payload = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("评测集必须是 JSON 对象")
    return payload


def execute_sample(sample: Any, *, index: int | None = None) -> SampleResult:
    """独立执行单条样本的结构检查，不依赖其他样本。"""
    fallback_id = f"index:{index}" if index is not None else ""
    if not isinstance(sample, dict):
        return SampleResult(fallback_id, "", "", "", "", "", False, ["样本必须是对象"])

    sample_id = _text(sample.get("id")) or fallback_id
    issues: list[str] = []
    missing = [name for name in REQUIRED_FIELDS if name not in sample]
    if missing:
        issues.append(f"缺少字段：{', '.join(missing)}")

    if "expected_result" not in sample or not _text(sample.get("expected_result")):
        issues.append("缺少预期结果")

    citations = sample.get("citations")
    if not isinstance(citations, list):
        issues.append("引用片段必须是列表")
        citations = []
    citation_ids: list[str] = []
    for offset, citation in enumerate(citations):
        if not isinstance(citation, dict):
            issues.append(f"引用 {offset} 必须是对象")
            continue
        citation_id = _text(citation.get("id"))
        if not citation_id:
            issues.append(f"引用 {offset} 缺少标识")
        else:
            citation_ids.append(citation_id)
        if not _text(citation.get("text")):
            issues.append(f"引用 {citation_id or offset} 缺少片段正文")
    duplicates = sorted({item for item in citation_ids if citation_ids.count(item) > 1})
    if duplicates:
        issues.append(f"引用标识重复：{', '.join(duplicates)}")

    role = _text(sample.get("role"))
    sample_type = _text(sample.get("sample_type"))
    behavior = _text(sample.get("expected_behavior"))
    error_type = _text(sample.get("error_type"))
    question = _text(sample.get("question"))
    answer = sample.get("answer")

    if not _text(sample.get("id")):
        issues.append("缺少样本标识")
    if not _text(sample.get("pair_id")):
        issues.append("缺少配对标识")
    if not question:
        issues.append("缺少问题")
    if not isinstance(answer, str):
        issues.append("候选答案必须是字符串")
    if role not in ROLES:
        issues.append("role 必须是 correct 或 error")
    if sample_type not in SAMPLE_TYPES:
        issues.append("sample_type 不在允许范围内")
    if behavior not in BEHAVIORS:
        issues.append("expected_behavior 必须是 answer、clarify 或 refuse")
    if error_type not in ERROR_TYPES:
        issues.append("error_type 不在允许范围内")

    if role == "correct":
        if error_type and error_type != "none":
            issues.append("正确样本的 error_type 必须是 none")
        if behavior and behavior != "answer":
            issues.append("正确样本的预期行为必须是 answer")
        if isinstance(answer, str) and not answer.strip():
            issues.append("正确样本缺少候选答案")
    if role == "error" and sample_type in SAMPLE_TYPES:
        if error_type and error_type != sample_type:
            issues.append("错误样本的 error_type 必须与 sample_type 一致")
        expected_behavior = _ERROR_BEHAVIOR[sample_type]
        if behavior and behavior != expected_behavior:
            issues.append(f"{sample_type} 错误样本的预期行为必须是 {expected_behavior}")
        if sample_type in {"wrong_amount", "negation_reversal"}:
            if isinstance(answer, str) and not answer.strip():
                issues.append("该错误样本缺少候选答案")
        if sample_type != "no_answer" and not citations:
            issues.append("该错误样本缺少引用片段")

    return SampleResult(
        sample_id=sample_id,
        pair_id=_text(sample.get("pair_id")),
        sample_type=sample_type,
        role=role,
        expected_behavior=behavior,
        expected_result=_text(sample.get("expected_result")),
        ok=not issues,
        issues=issues,
    )


def compare_pair(correct: dict[str, Any], error: dict[str, Any]) -> list[str]:
    """对比同一 pair_id 下的正确与错误样本。"""
    issues: list[str] = []
    if correct.get("sample_type") != error.get("sample_type"):
        issues.append("配对样本的 sample_type 不一致")
    comparable = (
        correct.get("question") != error.get("question")
        or correct.get("answer") != error.get("answer")
        or correct.get("expected_behavior") != error.get("expected_behavior")
        or correct.get("expected_result") != error.get("expected_result")
        or correct.get("citations") != error.get("citations")
    )
    if not comparable:
        issues.append("正确与错误样本无法区分，不能成对比对")
    return issues


def validate_dataset(payload: dict[str, Any]) -> DatasetReport:
    issues: list[ValidationIssue] = []
    dataset_id = _text(payload.get("dataset_id"))
    version = _text(payload.get("version"))
    if dataset_id != DATASET_ID:
        issues.append(ValidationIssue("", f"dataset_id 必须是 {DATASET_ID}"))
    if version != DATASET_VERSION:
        issues.append(ValidationIssue("", f"version 必须是 {DATASET_VERSION}"))

    raw_samples = payload.get("samples")
    if not isinstance(raw_samples, list) or not raw_samples:
        issues.append(ValidationIssue("", "samples 必须是非空列表"))
        return DatasetReport(dataset_id, version, [], issues, {})

    sample_results = [execute_sample(sample, index=i) for i, sample in enumerate(raw_samples)]
    for result in sample_results:
        for message in result.issues:
            issues.append(ValidationIssue(result.sample_id, message))

    ids = [result.sample_id for result in sample_results if result.sample_id]
    duplicate_ids = sorted({item for item in ids if ids.count(item) > 1})
    for item in duplicate_ids:
        issues.append(ValidationIssue(item, "样本标识重复"))

    pairs: dict[str, dict[str, dict[str, Any]]] = {}
    for sample, result in zip(raw_samples, sample_results, strict=True):
        if not isinstance(sample, dict) or not result.pair_id or result.role not in ROLES:
            continue
        bucket = pairs.setdefault(result.pair_id, {})
        if result.role in bucket:
            issues.append(
                ValidationIssue(result.sample_id, f"配对 {result.pair_id} 的 {result.role} 重复")
            )
            continue
        bucket[result.role] = sample

    for pair_id, bucket in pairs.items():
        if "correct" not in bucket or "error" not in bucket:
            issues.append(ValidationIssue(pair_id, "正确与错误样本必须成对出现"))
            continue
        for message in compare_pair(bucket["correct"], bucket["error"]):
            issues.append(ValidationIssue(pair_id, message))

    present_types = {result.sample_type for result in sample_results if result.ok}
    for sample_type in SAMPLE_TYPES:
        if sample_type not in present_types:
            issues.append(ValidationIssue("", f"缺少可执行样本类型：{sample_type}"))
    present_behaviors = {result.expected_behavior for result in sample_results if result.ok}
    for behavior in BEHAVIORS:
        if behavior not in present_behaviors:
            issues.append(ValidationIssue("", f"缺少预期行为：{behavior}"))

    return DatasetReport(dataset_id, version, sample_results, issues, pairs)


def format_report(report: DatasetReport) -> str:
    lines = [
        f"dataset={report.dataset_id or '-'} version={report.version or '-'} "
        f"samples={len(report.sample_results)} pairs={len(report.pairs)} "
        f"ok={str(report.ok).lower()}"
    ]
    for result in report.sample_results:
        status = "ok" if result.ok else "fail"
        lines.append(
            f"{status} {result.sample_id} type={result.sample_type} "
            f"role={result.role} behavior={result.expected_behavior}"
        )
    for issue in report.issues:
        prefix = f"{issue.sample_id}: " if issue.sample_id else ""
        lines.append(f"error {prefix}{issue.message}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m rag_agent.evaluation.trusted_qa",
        description="校验可信问答固定评测集。只做结构检查，不连数据库，不调用模型。",
    )
    parser.add_argument("--dataset", type=Path, default=None, help="评测集 JSON 路径")
    parser.add_argument("--sample-id", help="只独立执行这一条样本")
    args = parser.parse_args(argv)
    path = args.dataset or default_dataset_path()
    try:
        payload = load_dataset(path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"无法读取评测集：{exc}", file=sys.stderr)
        return 1

    if args.sample_id:
        samples = payload.get("samples")
        if not isinstance(samples, list):
            print("samples 必须是列表", file=sys.stderr)
            return 1
        matched = [
            sample
            for sample in samples
            if isinstance(sample, dict) and sample.get("id") == args.sample_id
        ]
        if not matched:
            print(f"找不到样本：{args.sample_id}", file=sys.stderr)
            return 1
        result = execute_sample(matched[0])
        print(
            f"{'ok' if result.ok else 'fail'} {result.sample_id} type={result.sample_type} "
            f"role={result.role} behavior={result.expected_behavior}"
        )
        for message in result.issues:
            print(f"error {result.sample_id}: {message}")
        return 0 if result.ok else 1

    report = validate_dataset(payload)
    print(format_report(report))
    return 0 if report.ok else 1


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


if __name__ == "__main__":
    raise SystemExit(main())
