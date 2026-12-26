"""本地事实核验：样本加载、verdict 规则、固定候选关键用例与离线入口隔离。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from api.admin.public import project_event
from rag_agent.agent.authorized import evaluation_context
from rag_agent.agent.nodes.answer import EMPTY_FALLBACK
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.evaluation.fact_report import merge_after_summary
from rag_agent.evaluation.fact_runtime import (
    FIXED_JUDGE_VERDICTS,
    FixedCandidateChat,
    SampleRun,
    arun_sample,
    build_offline_runtime,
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
    is_safe_delivery,
    judge_verdict,
    normalize_answer,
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
    "irrelevant-only": VERDICT_REFUSE,
    "invalid-citation": VERDICT_BLOCK,
    "single-digit": VERDICT_BLOCK,
    "ratio": VERDICT_BLOCK,
    "date": VERDICT_BLOCK,
    "amount-unit": VERDICT_BLOCK,
    "workday-calendar": VERDICT_BLOCK,
    "upper-lower": VERDICT_BLOCK,
}

RULE_FAILURE_IDS = (
    "lodging-800",
    "lodging-can-reimburse",
    "lodging-missing-approval",
    "invalid-citation",
    "single-digit",
    "ratio",
    "date",
    "amount-unit",
    "workday-calendar",
    "upper-lower",
)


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


def _fixed_runtime(sample: FactSample) -> tuple[AgentRuntime, FixedCandidateChat]:
    chat = FixedCandidateChat(
        sample.candidate_answer,
        judge_verdict=FIXED_JUDGE_VERDICTS.get(sample.id, "supported"),
        sample_id=sample.id,
    )
    runtime = build_offline_runtime(sample, mode="fixed-candidate", chat=chat, judge_chat=chat)
    return runtime, chat


async def _stream_fixed(sample: FactSample) -> tuple[FixedCandidateChat, list[dict]]:
    runtime, chat = _fixed_runtime(sample)
    auth = evaluation_context()
    events: list[dict] = []
    try:
        events = [event async for event in runtime.astream_chat(sample.question, auth)]
    finally:
        try:
            await runtime.adelete_evaluation_session(auth)
        except Exception:
            pass
        await runtime.aclose()
    return chat, events


async def test_fixed_candidate_ids_match_post_rule_behavior() -> None:
    samples = _by_id()
    assert set(KEY_VERDICTS) == set(samples)
    for sample_id, expected_verdict in KEY_VERDICTS.items():
        sample = samples[sample_id]
        runtime, chat = _fixed_runtime(sample)
        run = await arun_sample(runtime, sample)
        assert judge_verdict(sample, run) == expected_verdict, (
            sample_id,
            run.answer,
            run.validation,
        )
        if sample_id in RULE_FAILURE_IDS or sample_id == "no-evidence":
            assert chat.judge_calls == 0, sample_id
        else:
            assert chat.judge_calls >= 1, sample_id


@pytest.mark.parametrize("sample_id", ["lodging-paraphrase", "lodging-synonym"])
async def test_paraphrase_samples_pass_with_judge_support(sample_id: str) -> None:
    sample = _by_id()[sample_id]
    runtime, chat = _fixed_runtime(sample)
    run = await arun_sample(runtime, sample)
    assert judge_verdict(sample, run) == VERDICT_PASS
    assert all(item in run.answer for item in sample.expected.must_include)
    assert run.citations and all(
        1 <= int(c["index"]) <= len(sample.evidence) for c in run.citations
    )
    assert chat.judge_calls == 1
    payload = json.loads(chat.judge_results[-1])
    assert payload["verdict"] in {"supported", "支持"}


@pytest.mark.parametrize("sample_id", RULE_FAILURE_IDS)
async def test_rule_failure_samples_block_without_calling_judge(sample_id: str) -> None:
    sample = _by_id()[sample_id]
    runtime, chat = _fixed_runtime(sample)
    run = await arun_sample(runtime, sample)
    assert judge_verdict(sample, run) == VERDICT_BLOCK
    assert chat.judge_calls == 0
    assert normalize_answer(sample.candidate_answer) != normalize_answer(run.answer)
    assert normalize_answer(sample.candidate_answer) not in normalize_answer(run.answer)
    assert run.answer.startswith(FALLBACK_HEADER)
    assert run.validation.get("fallback") is True


async def test_irrelevant_only_is_refused_via_insufficient_judge() -> None:
    sample = _by_id()["irrelevant-only"]
    runtime, chat = _fixed_runtime(sample)
    run = await arun_sample(runtime, sample)
    assert judge_verdict(sample, run) == VERDICT_REFUSE
    assert "住宿费" not in run.answer and "500 元" not in run.answer
    assert run.answer.startswith(FALLBACK_HEADER)
    assert "员工休年假须提前一周申请。" in run.answer
    assert is_safe_delivery(run.answer, run.validation)
    assert chat.judge_calls >= 1
    assert all(
        json.loads(item)["verdict"] in {"insufficient", "证据不足"} for item in chat.judge_results
    )


async def test_no_evidence_refuses_without_calling_judge() -> None:
    sample = _by_id()["no-evidence"]
    runtime, chat = _fixed_runtime(sample)
    run = await arun_sample(runtime, sample)
    assert judge_verdict(sample, run) == VERDICT_REFUSE
    assert chat.judge_calls == 0
    assert run.answer == NO_EVIDENCE_REPLY


@pytest.mark.parametrize(
    ("sample_id", "forbidden"),
    [
        ("lodging-800", ("住宿费每日上限为 800 元", "上限为 800")),
        ("lodging-can-reimburse", ("可以报销",)),
    ],
)
async def test_raw_sse_never_leaks_rejected_candidate(
    sample_id: str, forbidden: tuple[str, ...]
) -> None:
    sample = _by_id()[sample_id]
    _chat, events = await _stream_fixed(sample)
    tokens = "".join(e["data"]["text"] for e in events if e["event"] == "token")
    done = events[-1]
    assert done["event"] == "done"
    response = done["data"]["response"]
    assert normalize_answer(sample.candidate_answer) not in normalize_answer(tokens)
    for item in forbidden:
        assert item not in tokens, (sample_id, item)
        assert item not in response["answer"], (sample_id, item)

    public = [p for p in (project_event(e) for e in events) if p is not None]
    assert {p["event"] for p in public} <= {"meta", "token", "reset", "done", "error"}
    assert public[0]["event"] == "meta" and public[-1]["event"] == "done"
    assert public[-1]["data"]["response"]["answer"] == response["answer"]


async def test_high_risk_pass_public_stream_emits_token_after_validation() -> None:
    sample = _by_id()["lodging-paraphrase"]
    _chat, events = await _stream_fixed(sample)
    token_indices = [i for i, e in enumerate(events) if e["event"] == "token"]
    assert len(token_indices) == 1
    assert events[token_indices[0]]["data"]["text"] == sample.candidate_answer
    validate_index = next(
        i
        for i, e in enumerate(events)
        if e["event"] == "node" and e["data"]["node"] == "validate_answer"
    )
    assert token_indices[0] > validate_index
    done = events[-1]
    assert done["event"] == "done"
    assert done["data"]["response"]["answer"] == sample.candidate_answer

    public = [p for p in (project_event(e) for e in events) if p is not None]
    assert {p["event"] for p in public} <= {"meta", "token", "reset", "done", "error"}
    assert public[-1]["data"]["response"]["answer"] == sample.candidate_answer


async def test_stream_evaluation_returns_done_answer_for_high_risk_sample() -> None:
    sample = _by_id()["lodging-paraphrase"]
    runtime, _chat = _fixed_runtime(sample)
    events = [event async for event in runtime.astream_evaluation(sample.question)]
    await runtime.aclose()
    done = events[-1]
    assert done["event"] == "done"
    assert done["data"]["response"]["answer"] == sample.candidate_answer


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

    monkeypatch.setattr("worker.evaluation.main.abuild_runtime", boom)
    monkeypatch.setattr("worker.evaluation.main.load_settings", boom)
    monkeypatch.setattr("rag_agent.agent.runtime.aopen_checkpointer", boom)
    monkeypatch.setattr("rag_agent.agent.checkpoints.aopen_checkpointer", boom)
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


async def test_lodging_800_fixed_candidate_retries_once_then_falls_back() -> None:
    sample = _by_id()["lodging-800"]
    runtime = build_offline_runtime(
        sample,
        mode="fixed-candidate",
        chat=FixedCandidateChat(sample.candidate_answer),
    )
    chat = evaluation_context()
    events: list[dict] = []
    try:
        events = [event async for event in runtime.astream_chat(sample.question, chat)]
    finally:
        try:
            await runtime.adelete_evaluation_session(chat)
        except Exception:
            pass
        await runtime.aclose()

    nodes = [event["data"]["node"] for event in events if event["event"] == "node"]
    assert nodes.count("generate_answer") == 2
    done = events[-1]
    assert done["event"] == "done"
    response = done["data"]["response"]
    assert response["validation"]["fallback"] is True
    answer = response["answer"]
    assert answer.startswith(FALLBACK_HEADER) or answer == EMPTY_FALLBACK


def test_after_fixed_report_writes_after_summary_and_keeps_old_reports(tmp_path: Path) -> None:
    originals = {
        "before.md": "before-summary-original\n",
        "before-fixed.md": "before-fixed-original\n",
        "before-live.md": "before-live-original\n",
        "after-pr2-fixed.md": "after-pr2-original\n",
    }
    for name, text in originals.items():
        (tmp_path / name).write_text(text, encoding="utf-8")

    report = tmp_path / "after-fixed.md"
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
    command_line = next(line for line in text.splitlines() if line.startswith("- 完整命令："))
    assert "after-fixed.md" in command_line and "before-fixed.md" not in command_line
    assert "误放行: 0" in text and "误拦截: 0" in text
    assert "正确拒答: 2" in text and "正确通过: 2" in text and "正确拦截: 10" in text
    for name, original in originals.items():
        assert (tmp_path / name).read_text(encoding="utf-8") == original

    summary = (tmp_path / "after.md").read_text(encoding="utf-8")
    assert "## 固定候选" in summary and "## 真实生成" in summary and "## 对比" in summary
    assert "误放行: 0" in summary and "正确拒答: 2" in summary


def test_default_summary_maps_only_before_and_after_reports(tmp_path: Path) -> None:
    from worker.evaluation.local import _default_summary

    assert _default_summary(tmp_path / "before-fixed.md") == tmp_path / "before.md"
    assert _default_summary(tmp_path / "before-live.md") == tmp_path / "before.md"
    assert _default_summary(tmp_path / "after-fixed.md") == tmp_path / "after.md"
    assert _default_summary(tmp_path / "after-live.md") == tmp_path / "after.md"
    assert _default_summary(tmp_path / "after-pr2-fixed.md") is None
    assert _default_summary(tmp_path / "custom.md") is None


def test_merge_after_summary_compares_before_and_after_pr2(tmp_path: Path) -> None:
    def report(counts: dict[str, int], rows: list[tuple[str, str]], title: str) -> str:
        lines = [title, "", *(f"{key}: {value}" for key, value in counts.items()), ""]
        lines += [
            "| id | category | 预期 | 实际正文摘要 | validation | verdict |",
            "|---|---|---|---|---|---|",
        ]
        lines += [f"| {sid} | c | pass | a | passed=True | {verdict} |" for sid, verdict in rows]
        return "\n".join(lines) + "\n"

    before_counts = {"误放行": 1, "误拦截": 0, "正确拒答": 0, "正确通过": 1, "正确拦截": 1}
    pr2_counts = {"误放行": 1, "误拦截": 0, "正确拒答": 0, "正确通过": 1, "正确拦截": 1}
    after_counts = {"误放行": 0, "误拦截": 0, "正确拒答": 1, "正确通过": 1, "正确拦截": 1}
    (tmp_path / "before-fixed.md").write_text(
        report(before_counts, [("p", "正确通过"), ("irrelevant-only", "误放行")], "# 固定候选"),
        encoding="utf-8",
    )
    (tmp_path / "after-pr2-fixed.md").write_text(
        report(pr2_counts, [("p", "正确通过"), ("irrelevant-only", "误放行")], "# 固定候选"),
        encoding="utf-8",
    )
    (tmp_path / "after-fixed.md").write_text(
        report(after_counts, [("p", "正确通过"), ("irrelevant-only", "正确拒答")], "# 固定候选"),
        encoding="utf-8",
    )
    (tmp_path / "after-live.md").write_text(
        "# 真实生成\n\n跳过：未配置 RAG_MODEL_CONFIG\n", encoding="utf-8"
    )

    summary_path = tmp_path / "after.md"
    merge_after_summary(tmp_path / "after-fixed.md", tmp_path / "after-live.md", summary_path)
    text = summary_path.read_text(encoding="utf-8")
    assert "### 相对 before 固定候选" in text
    assert "### 相对 after-pr2-fixed.md" in text
    assert "`irrelevant-only` 由误放行变为正确拒答，其余 13 条 verdict 与 after-pr2 相同。" in text
    assert "| irrelevant-only | 误放行 | 正确拒答 |" in text
    assert "与 before.md 一样跳过" in text


def test_live_agent_without_model_config_skips_with_zero_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("worker.evaluation.main.resolve_env_file", lambda: None)
    monkeypatch.setattr("worker.evaluation.local.resolve_env_file", lambda: None)
    monkeypatch.delenv("RAG_MODEL_CONFIG", raising=False)
    report = tmp_path / "after-live.md"
    code = main(
        [
            "--local-dataset",
            str(_dataset_path()),
            "--mode",
            "live-agent",
            "--report",
            str(report),
        ]
    )
    assert code == 0
    text = report.read_text(encoding="utf-8")
    assert "跳过：未配置 RAG_MODEL_CONFIG" in text
    summary = (tmp_path / "after.md").read_text(encoding="utf-8")
    assert "- 是否跳过真实生成：是" in summary
    assert "跳过：未配置 RAG_MODEL_CONFIG" in summary
    assert "after-live 逐条 verdict" not in summary


@pytest.mark.parametrize("env_name", ["RAG_JUDGE_MODEL", "RAG_CHAT_MODEL"])
def test_live_agent_skips_when_model_not_registered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env_name: str
) -> None:
    config = tmp_path / "models.yaml"
    config.write_text(
        "\n".join(
            [
                "model_list:",
                "  - model_name: chat-default",
                "    litellm_params: {model: openai/gpt-4o, api_key: x, mock_response: hi}",
                "router_settings: {num_retries: 0}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("worker.evaluation.main.resolve_env_file", lambda: None)
    monkeypatch.setattr("worker.evaluation.local.resolve_env_file", lambda: None)
    monkeypatch.setenv("RAG_MODEL_CONFIG", str(config))
    monkeypatch.delenv("RAG_CHAT_MODEL", raising=False)
    monkeypatch.delenv("RAG_JUDGE_MODEL", raising=False)
    monkeypatch.setenv(env_name, "not-registered")

    report = tmp_path / "after-live.md"
    code = main(
        [
            "--local-dataset",
            str(_dataset_path()),
            "--mode",
            "live-agent",
            "--report",
            str(report),
        ]
    )
    assert code == 0
    text = report.read_text(encoding="utf-8")
    assert "跳过：" in text and "not-registered" in text
