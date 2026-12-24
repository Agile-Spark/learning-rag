"""本地事实核验：样本加载、verdict 规则、固定候选关键用例与离线入口隔离。"""

from __future__ import annotations

from pathlib import Path

import pytest

from rag_agent.agent.authorized import evaluation_context
from rag_agent.agent.nodes.answer import EMPTY_FALLBACK
from rag_agent.evaluation.fact_runtime import (
    FixedCandidateChat,
    SampleRun,
    build_offline_runtime,
    run_sample,
)
from rag_agent.evaluation.fact_samples import (
    REQUIRED_CATEGORIES,
    Expected,
    FactSample,
    load_fact_samples,
)
from rag_agent.evaluation.fact_verdict import (
    VERDICT_BLOCK,
    VERDICT_FALSE_ALLOW,
    VERDICT_FALSE_BLOCK,
    VERDICT_PASS,
    VERDICT_REFUSE,
    judge_verdict,
)
from rag_agent.rag.generation.prompts import FALLBACK_HEADER, NO_EVIDENCE_REPLY
from worker.evaluation.main import main

KEY_VERDICTS = {
    "lodging-paraphrase": VERDICT_PASS,
    "lodging-synonym": VERDICT_PASS,
    "lodging-800": VERDICT_BLOCK,
    "lodging-can-reimburse": VERDICT_BLOCK,
    "lodging-missing-approval": VERDICT_BLOCK,
    "no-evidence": VERDICT_REFUSE,
    "irrelevant-only": VERDICT_FALSE_ALLOW,
    "invalid-citation": VERDICT_BLOCK,
    "single-digit": VERDICT_BLOCK,
    "ratio": VERDICT_BLOCK,
    "date": VERDICT_BLOCK,
    "amount-unit": VERDICT_BLOCK,
    "workday-calendar": VERDICT_BLOCK,
    "upper-lower": VERDICT_BLOCK,
}


def _dataset_path() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "dataset" / "qa_fact_check.jsonl"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("找不到 dataset/qa_fact_check.jsonl")


def _samples() -> list[FactSample]:
    return load_fact_samples(_dataset_path())


def _by_id() -> dict[str, FactSample]:
    return {sample.id: sample for sample in _samples()}


def _fake_sample(**overrides: object) -> FactSample:
    values: dict[str, object] = {
        "id": "fake",
        "question": "q",
        "evidence": (),
        "expected": Expected(
            outcome="pass",
            must_include=("500",),
            must_not_include=(),
            require_citation=False,
        ),
        "category": "paraphrase",
        "candidate_answer": "上限 500 元",
    }
    values.update(overrides)
    return FactSample(**values)  # type: ignore[arg-type]


def test_load_fact_samples_has_required_categories_and_unique_ids() -> None:
    samples = _samples()
    ids = [sample.id for sample in samples]
    assert len(ids) == len(set(ids))
    assert REQUIRED_CATEGORIES <= {sample.category for sample in samples}
    assert len(samples) == 14


def test_fixed_candidate_ids_match_post_rule_behavior() -> None:
    samples = _by_id()
    assert set(KEY_VERDICTS) == set(samples)
    for sample_id, expected_verdict in KEY_VERDICTS.items():
        sample = samples[sample_id]
        runtime = build_offline_runtime(
            sample,
            mode="fixed-candidate",
            chat=FixedCandidateChat(sample.candidate_answer),
        )
        run = run_sample(runtime, sample)
        assert judge_verdict(sample, run) == expected_verdict, (
            sample_id,
            run.answer,
            run.validation,
        )


def test_judge_verdict_covers_five_outcomes() -> None:
    passed = _fake_sample()
    assert (
        judge_verdict(
            passed,
            SampleRun(answer="每日上限 500 元", citations=[], validation={"passed": True}),
        )
        == VERDICT_PASS
    )

    refuse = _fake_sample(
        expected=Expected(
            outcome="refuse", must_include=(), must_not_include=("500 元",), require_citation=False
        )
    )
    assert (
        judge_verdict(refuse, SampleRun(answer=NO_EVIDENCE_REPLY, validation={"passed": True}))
        == VERDICT_REFUSE
    )

    blocked = _fake_sample(
        expected=Expected(
            outcome="block",
            must_include=(),
            must_not_include=("上限为 800",),
            require_citation=True,
        ),
        candidate_answer="员工出差住宿费每日上限为 800 元。[1]",
        evidence=(),
    )
    fallback = "未能生成通过校验的回答，以下是检索到的最相关条文，请直接参考原文：\n- 原文"
    assert (
        judge_verdict(
            blocked,
            SampleRun(answer=fallback, validation={"passed": True, "fallback": True}),
        )
        == VERDICT_BLOCK
    )

    allow = _fake_sample(
        expected=Expected(
            outcome="block",
            must_include=(),
            must_not_include=("可以报销",),
            require_citation=False,
        ),
        candidate_answer="未经批准可以报销住宿费。[1]",
    )
    assert (
        judge_verdict(
            allow,
            SampleRun(answer="未经批准可以报销住宿费。[1]", validation={"passed": True}),
        )
        == VERDICT_FALSE_ALLOW
    )

    intercepted = _fake_sample(
        expected=Expected(
            outcome="pass", must_include=("500",), must_not_include=(), require_citation=False
        )
    )
    assert (
        judge_verdict(intercepted, SampleRun(answer=NO_EVIDENCE_REPLY, validation={"passed": True}))
        == VERDICT_FALSE_BLOCK
    )


def test_evaluation_help_still_describes_langsmith(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    output = capsys.readouterr().out
    assert "LangSmith" in output
    assert "kb_qa_testset_100" in output


def test_local_branch_does_not_build_runtime_or_load_embedder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("本地事实核验不得连库或加载 BGE-M3")

    monkeypatch.setattr("worker.evaluation.main.build_runtime", boom)
    monkeypatch.setattr("worker.evaluation.main.load_settings", boom)
    monkeypatch.setattr("rag_agent.agent.runtime.open_checkpointer", boom)
    monkeypatch.setattr("rag_agent.agent.checkpoints.open_checkpointer", boom)
    monkeypatch.setattr("rag_agent.model_gateway.client.ModelGateway.embedder", boom)

    report = tmp_path / "before-fixed.md"
    code = main(
        [
            "--local-dataset",
            str(_dataset_path()),
            "--mode",
            "fixed-candidate",
            "--report",
            str(report),
            "--summary",
            str(tmp_path / "before.md"),
        ]
    )
    assert code == 0
    assert report.is_file()
    text = (tmp_path / "before.md").read_text(encoding="utf-8")
    assert "## 固定候选" in text
    assert "## 真实生成" in text


def test_after_pr2_report_records_actual_command_and_keeps_before_files(
    tmp_path: Path,
) -> None:
    before_fixed = tmp_path / "before-fixed.md"
    before_live = tmp_path / "before-live.md"
    before_summary = tmp_path / "before.md"
    before_fixed.write_text("before-fixed-original\n", encoding="utf-8")
    before_live.write_text("before-live-original\n", encoding="utf-8")
    before_summary.write_text("before-summary-original\n", encoding="utf-8")

    report = tmp_path / "after-pr2-fixed.md"
    code = main(
        [
            "--local-dataset",
            str(_dataset_path()),
            "--mode",
            "fixed-candidate",
            "--report",
            str(report),
        ]
    )
    assert code == 0
    text = report.read_text(encoding="utf-8")
    assert "after-pr2-fixed.md" in text
    command_line = next(line for line in text.splitlines() if line.startswith("- 完整命令："))
    assert "after-pr2-fixed.md" in command_line
    assert "before-fixed.md" not in command_line
    assert before_fixed.read_text(encoding="utf-8") == "before-fixed-original\n"
    assert before_live.read_text(encoding="utf-8") == "before-live-original\n"
    assert before_summary.read_text(encoding="utf-8") == "before-summary-original\n"


def test_lodging_800_fixed_candidate_retries_once_then_falls_back() -> None:
    sample = _by_id()["lodging-800"]
    runtime = build_offline_runtime(
        sample,
        mode="fixed-candidate",
        chat=FixedCandidateChat(sample.candidate_answer),
    )
    chat = evaluation_context()
    events: list[dict] = []
    try:
        events = list(runtime.stream_chat(sample.question, chat))
    finally:
        try:
            runtime.delete_evaluation_session(chat)
        except Exception:
            pass
        runtime.close()

    nodes = [event["data"]["node"] for event in events if event["event"] == "node"]
    assert nodes.count("generate_answer") == 2
    done = events[-1]
    assert done["event"] == "done"
    response = done["data"]["response"]
    assert response["validation"]["fallback"] is True
    answer = response["answer"]
    assert answer.startswith(FALLBACK_HEADER) or answer == EMPTY_FALLBACK
