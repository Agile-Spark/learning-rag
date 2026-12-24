"""可信问答固定评测集：类型覆盖、成对比对与结构校验。"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from rag_agent.evaluation.trusted_qa import (
    BEHAVIORS,
    SAMPLE_TYPES,
    compare_pair,
    default_dataset_path,
    execute_sample,
    load_dataset,
    main,
    validate_dataset,
)


def test_ac1_each_type_has_independently_executable_paired_samples() -> None:
    payload = load_dataset()
    report = validate_dataset(payload)
    assert report.ok, [issue.message for issue in report.issues]

    by_type: dict[str, list[dict]] = {sample_type: [] for sample_type in SAMPLE_TYPES}
    for sample in payload["samples"]:
        result = execute_sample(sample)
        assert result.ok, result.issues
        by_type[sample["sample_type"]].append(sample)

    for sample_type in SAMPLE_TYPES:
        samples = by_type[sample_type]
        assert samples, f"{sample_type} 缺少可独立执行的样本"
        roles = {sample["role"] for sample in samples}
        assert roles == {"correct", "error"}

    behaviors = {sample["expected_behavior"] for sample in payload["samples"]}
    assert set(BEHAVIORS) <= behaviors

    for pair_id, bucket in report.pairs.items():
        assert set(bucket) == {"correct", "error"}, pair_id
        assert compare_pair(bucket["correct"], bucket["error"]) == []
        correct = execute_sample(bucket["correct"])
        error = execute_sample(bucket["error"])
        assert correct.ok and error.ok
        assert correct.sample_type == error.sample_type
        assert (
            bucket["correct"]["question"] != bucket["error"]["question"]
            or bucket["correct"]["answer"] != bucket["error"]["answer"]
            or bucket["correct"]["expected_behavior"] != bucket["error"]["expected_behavior"]
        )


def test_ac1_cli_can_execute_one_sample_without_the_rest() -> None:
    assert main(["--sample-id", "v1-amount-01-error"]) == 0
    assert main(["--sample-id", "missing-sample"]) == 1


def test_ac2_default_dataset_validates_without_models_or_customer_files() -> None:
    path = default_dataset_path()
    assert path.is_file()
    assert "data/" not in path.as_posix()
    report = validate_dataset(load_dataset(path))
    assert report.ok
    assert main([]) == 0


def test_ac2_missing_expected_result_fails_validation(tmp_path: Path) -> None:
    payload = deepcopy(load_dataset())
    del payload["samples"][0]["expected_result"]
    report = validate_dataset(payload)
    assert not report.ok
    assert any("缺少预期结果" in issue.message for issue in report.issues)

    payload["samples"][0]["expected_result"] = "   "
    report = validate_dataset(payload)
    assert not report.ok
    assert any("缺少预期结果" in issue.message for issue in report.issues)

    broken = tmp_path / "missing.json"
    broken.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert main(["--dataset", str(broken)]) == 1


def test_ac2_duplicate_citation_ids_fail_validation(tmp_path: Path) -> None:
    payload = deepcopy(load_dataset())
    sample = next(item for item in payload["samples"] if item["id"] == "v1-amount-01-correct")
    sample["citations"][1]["id"] = sample["citations"][0]["id"]
    result = execute_sample(sample)
    assert not result.ok
    assert any("引用标识重复" in message for message in result.issues)

    report = validate_dataset(payload)
    assert not report.ok
    assert any("引用标识重复" in issue.message for issue in report.issues)

    broken = tmp_path / "dup.json"
    broken.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert main(["--dataset", str(broken)]) == 1
