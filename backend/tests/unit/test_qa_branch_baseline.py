"""多分支问答质量基线：AC-1 报告元数据与三流水线覆盖，AC-2 拒答计量与离线核对。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rag_agent.agent.planning.prompts import (
    build_agentic_messages,
    build_fast_route_messages,
    build_plan_messages,
)
from rag_agent.evaluation.branch_baseline import (
    BRANCHES,
    BranchForcedChat,
    compare_manifests,
    run_branch,
)
from rag_agent.evaluation.fact_runtime import FixedCandidateChat
from rag_agent.evaluation.fact_samples import FactSample, load_fact_samples
from worker.evaluation.main import main


def _dataset_path() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "dataset" / "qa_fact_check.jsonl"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("找不到 dataset/qa_fact_check.jsonl")


def _samples() -> list[FactSample]:
    return load_fact_samples(_dataset_path())


def _run_baseline(tmp_path: Path, name: str = "baseline.md", compare: Path | None = None) -> Path:
    report = tmp_path / name
    argv = [
        "--local-dataset",
        str(_dataset_path()),
        "--mode",
        "multi-branch",
        "--report",
        str(report),
    ]
    if compare is not None:
        argv.extend(["--compare", str(compare)])
    code = main(argv)
    assert code == 0
    return report


def test_multi_branch_report_records_metadata_and_covers_three_pipelines(tmp_path: Path) -> None:
    report = _run_baseline(tmp_path)
    text = report.read_text(encoding="utf-8")
    assert "# 多分支问答质量基线" in text
    assert "生成时间：`" in text
    assert "git 提交：`" in text and "配置版本：`cfg-" in text
    assert "数据集：`dataset/qa_fact_check.jsonl`" in text
    assert "完整命令：`cd backend" in text and "--mode multi-branch" in text
    for branch in BRANCHES:
        assert f"### {branch}" in text

    manifest = json.loads(report.with_suffix(".json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["dataset"]["sample_count"] == 14
    assert manifest["config"]["answer_source"] == "fixed-candidate"
    assert set(manifest["branches"]) == set(BRANCHES)

    sample_ids = [sample.id for sample in _samples()]
    for branch in BRANCHES:
        section = manifest["branches"][branch]
        assert [row["sample_id"] for row in section["samples"]] == sample_ids
        assert section["counts"]["modes_executed"] == {branch: len(sample_ids)}
        assert section["counts"]["samples"] == len(sample_ids)
        for row in section["samples"]:
            assert row["actual_mode"] == branch
            assert row["latency_ms"] >= 0
            assert {"answered", "refused", "clarified", "has_citation", "validation_passed"} <= set(
                row["rules"]
            )
    assert text.count("| lodging-paraphrase |") == len(BRANCHES)


def test_baseline_counts_standard_refusal_as_refused_not_answered(tmp_path: Path) -> None:
    samples = _samples()
    rows = run_branch(samples, branch="standard")
    by_id = {row.sample_id: row for row in rows}
    no_evidence = by_id["no-evidence"]
    assert no_evidence.delivery == "refusal"
    assert no_evidence.rules["answered"] == 0
    assert no_evidence.rules["refused"] == 1
    assert no_evidence.rules["clarified"] == 0

    report = _run_baseline(tmp_path)
    manifest = json.loads(report.with_suffix(".json").read_text(encoding="utf-8"))
    counts = manifest["branches"]["standard"]["counts"]
    assert counts["answered"] == 2
    assert counts["refused"] == 1
    assert counts["fallback"] == 11
    assert counts["clarified"] == 0
    delivered = (
        counts["answered"]
        + counts["refused"]
        + counts["clarified"]
        + counts["fallback"]
        + counts["empty"]
        + counts["errors"]
    )
    assert delivered == counts["samples"] == 14
    text = report.read_text(encoding="utf-8")
    assert "成功回答只统计真正给出答案的样本" in text


def test_rerun_compare_passes_and_locates_changed_sample(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = _run_baseline(tmp_path)
    baseline_json = baseline.with_suffix(".json")

    rerun = tmp_path / "rerun.md"
    code = main(
        [
            "--local-dataset",
            str(_dataset_path()),
            "--mode",
            "multi-branch",
            "--report",
            str(rerun),
            "--compare",
            str(baseline_json),
        ]
    )
    assert code == 0
    assert "核对通过：42 条分支样本的规则得分与基线一致。" in capsys.readouterr().out

    manifest = json.loads(baseline_json.read_text(encoding="utf-8"))
    changed = manifest["branches"]["agentic"]["samples"][2]
    changed["rules"]["has_citation"] = 1 - int(changed["rules"]["has_citation"])
    tampered = tmp_path / "baseline-tampered.json"
    tampered.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    code = main(
        [
            "--local-dataset",
            str(_dataset_path()),
            "--mode",
            "multi-branch",
            "--report",
            str(tmp_path / "rerun2.md"),
            "--compare",
            str(tampered),
        ]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert "核对失败：评分差异 1 处" in out
    assert "| agentic |" in out
    assert changed["sample_id"] in out
    assert "rules.has_citation" in out


def test_compare_manifests_reports_missing_sample_and_branch() -> None:
    baseline = {
        "branches": {
            "standard": {
                "samples": [
                    {
                        "sample_id": "a",
                        "actual_mode": "standard",
                        "delivery": "answer",
                        "verdict": "正确通过",
                        "rules": {"answered": 1},
                    }
                ],
                "counts": {},
            }
        }
    }
    current = {
        "branches": {
            "standard": {
                "samples": [
                    {
                        "sample_id": "a",
                        "actual_mode": "standard",
                        "delivery": "answer",
                        "verdict": "正确通过",
                        "rules": {"answered": 1},
                    },
                    {
                        "sample_id": "b",
                        "actual_mode": "standard",
                        "delivery": "refusal",
                        "verdict": "正确拒答",
                        "rules": {"answered": 0},
                    },
                ],
                "counts": {},
            },
            "adaptive": {"samples": [], "counts": {}},
        }
    }
    diffs = compare_manifests(baseline, current)
    assert [(diff.branch, diff.sample_id, diff.field) for diff in diffs] == [
        ("standard", "b", "sample")
    ]


def test_compare_missing_file_returns_one(tmp_path: Path) -> None:
    code = main(
        [
            "--local-dataset",
            str(_dataset_path()),
            "--mode",
            "multi-branch",
            "--report",
            str(tmp_path / "baseline.md"),
            "--compare",
            str(tmp_path / "missing.json"),
        ]
    )
    assert code == 1


def test_forced_chat_pins_route_plan_and_agentic_tools() -> None:
    chat = BranchForcedChat(FixedCandidateChat("候选答案"), "agentic")
    fast = json.loads(chat.complete(build_fast_route_messages("问题", [])).text)
    assert fast == {"intent": "knowledge_qa", "needs_plan": True}
    plan = json.loads(chat.complete(build_plan_messages("问题", [])).text)
    assert plan["mode"] == "agentic"
    assert plan["signals"]["needs_iteration"] is True
    assert plan["actions"][0]["query"] == "问题"
    tool = json.loads(chat.complete(build_agentic_messages("问题", [], [])).text)
    assert tool == {"action": "tool", "name": "search_passages", "query": "问题", "titles": []}
    finish = json.loads(chat.complete(build_agentic_messages("问题", ["观察"], [])).text)
    assert finish == {"action": "finish"}
    assert chat.agentic_tool_calls == 2


def test_forced_chat_rejects_unknown_branch() -> None:
    with pytest.raises(ValueError):
        BranchForcedChat(FixedCandidateChat("候选答案"), "auto")
