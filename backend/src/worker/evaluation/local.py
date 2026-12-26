"""本地 JSONL 事实核验：固定候选、可选真实生成与多分支基线，不访问 LangSmith。"""

from __future__ import annotations

import logging
import os
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv

from rag_agent.config import DEFAULT_CHAT_MODEL, ConfigError, Settings
from rag_agent.config.settings import (
    parse_high_risk_keywords,
    parse_judge_model,
    parse_judge_timeout_seconds,
    resolve_env_file,
)
from rag_agent.evaluation.branch_baseline import (
    BRANCHES,
    arun_branch,
    build_manifest,
    compare_manifests,
    compare_notes,
    format_diffs,
    load_manifest,
    manifest_path,
    recorded_baseline_command,
    recorded_rerun_command,
    render_baseline_report,
    rerun_report_path,
    write_manifest,
)
from rag_agent.evaluation.fact_report import (
    SampleRow,
    find_repo_root,
    merge_after_summary,
    merge_before_summary,
    recorded_command,
    relative_to_root,
    render_mode_report,
    write_mode_report,
)
from rag_agent.evaluation.fact_runtime import (
    FIXED_JUDGE_VERDICTS,
    FixedCandidateChat,
    arun_sample,
    build_offline_runtime,
    offline_settings,
)
from rag_agent.evaluation.fact_samples import FactSample, FactSampleError, load_fact_samples
from rag_agent.evaluation.fact_verdict import judge_verdict
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.client import ModelGateway
from rag_agent.model_gateway.exceptions import ModelGatewayError

logger = logging.getLogger(__name__)


async def run_local(
    *,
    dataset: Path,
    mode: str,
    report: Path,
    summary: Path | None,
    compare: Path | None = None,
) -> int:
    _disable_tracing()
    if mode == "multi-branch":
        return await _run_multi_branch(dataset=dataset, report=report, compare=compare)
    try:
        samples = load_fact_samples(dataset)
    except FactSampleError as exc:
        logger.error("%s", exc)
        return 1

    repo_root = find_repo_root(dataset)
    command = recorded_command(mode, report, repo_root)
    skipped = False
    skip_reason = ""
    rows: list[SampleRow] = []

    live_settings = None
    judge_chat = None
    if mode == "live-agent":
        chat, skip_reason, live_settings, judge_chat = _live_chat()
        if chat is None:
            skipped = True
            logger.info("真实生成跳过：%s", skip_reason)
        else:
            rows = await _run_samples(
                samples, mode=mode, chat=chat, judge_chat=judge_chat, settings=live_settings
            )
    else:
        rows = await _run_fixed(samples)

    content = render_mode_report(
        mode=mode,
        command=command,
        rows=rows,
        skipped=skipped,
        skip_reason=skip_reason,
        repo_root=repo_root,
    )
    write_mode_report(report, content)
    summary_path = summary if summary is not None else _default_summary(report)
    if summary_path is not None:
        parent = summary_path.parent
        if summary_path.name == "before.md":
            merge_before_summary(
                parent / "before-fixed.md", parent / "before-live.md", summary_path
            )
        else:
            merge_after_summary(parent / "after-fixed.md", parent / "after-live.md", summary_path)
    return 0


async def _run_multi_branch(*, dataset: Path, report: Path, compare: Path | None) -> int:
    """三条流水线各跑一遍固定候选，写基线 Markdown 与机器可读 JSON。"""
    try:
        samples = load_fact_samples(dataset)
    except FactSampleError as exc:
        logger.error("%s", exc)
        return 1
    repo_root = find_repo_root(dataset)
    json_path = manifest_path(report)
    baseline = None
    if compare is not None:
        if not compare.is_file():
            logger.error("对照文件不存在：%s", compare)
            return 1
        if compare.resolve() == json_path.resolve():
            logger.error(
                "对照文件与本次输出 JSON 相同（%s），会覆盖基线数据；"
                "请让 --report 指向独立路径，例如 %s。",
                json_path,
                rerun_report_path(report),
            )
            return 2
        # 先读入基线内容，保证比较对象是写入前的那份数据。
        baseline = load_manifest(compare)

    command = recorded_baseline_command(report, repo_root)
    rerun_command = recorded_rerun_command(report, repo_root)
    branch_rows = {branch: await arun_branch(samples, branch=branch) for branch in BRANCHES}
    manifest = build_manifest(
        branch_rows=branch_rows,
        dataset=dataset,
        repo_root=repo_root,
        command=command,
        rerun_command=rerun_command,
        manifest_path=relative_to_root(json_path, repo_root),
    )
    write_manifest(json_path, manifest)
    write_mode_report(report, render_baseline_report(manifest))

    if baseline is None:
        return 0
    diffs = compare_manifests(baseline, manifest)
    notes = compare_notes(baseline, manifest)
    for note in notes:
        print(note)
    if diffs:
        print(f"核对失败：评分差异 {len(diffs)} 处，见下表。")
        print(format_diffs(diffs))
        return 1
    print(f"核对通过：{len(branch_rows) * len(samples)} 条分支样本的规则得分与基线一致。")
    return 0


async def _run_fixed(samples: list[FactSample]) -> list[SampleRow]:
    rows: list[SampleRow] = []
    for sample in samples:
        chat = FixedCandidateChat(
            sample.candidate_answer,
            judge_verdict=FIXED_JUDGE_VERDICTS.get(sample.id, "supported"),
            sample_id=sample.id,
        )
        runtime = build_offline_runtime(sample, mode="fixed-candidate", chat=chat, judge_chat=chat)
        run = await arun_sample(runtime, sample)
        rows.append(SampleRow(sample=sample, run=run, verdict=judge_verdict(sample, run)))
    return rows


async def _run_samples(
    samples: list[FactSample],
    *,
    mode: str,
    chat: ChatClient,
    judge_chat: ChatClient | None = None,
    settings: Settings | None = None,
) -> list[SampleRow]:
    rows: list[SampleRow] = []
    for sample in samples:
        runtime = build_offline_runtime(
            sample, mode=mode, chat=chat, judge_chat=judge_chat, settings=settings
        )
        run = await arun_sample(runtime, sample)
        rows.append(SampleRow(sample=sample, run=run, verdict=judge_verdict(sample, run)))
    return rows


def _live_chat() -> tuple[ChatClient | None, str, Settings | None, ChatClient | None]:
    env_file = resolve_env_file()
    if env_file:
        load_dotenv(env_file)
    raw = os.environ.get("RAG_MODEL_CONFIG", "").strip()
    if not raw:
        return None, "未配置 RAG_MODEL_CONFIG", None, None
    path = Path(raw).expanduser()
    if not path.is_file():
        return None, f"RAG_MODEL_CONFIG 指向的文件不存在：{path}", None, None
    chat_model = os.environ.get("RAG_CHAT_MODEL", "").strip() or DEFAULT_CHAT_MODEL
    try:
        settings = replace(
            offline_settings(),
            model_config_path=path,
            chat_model=chat_model,
            judge_model=parse_judge_model(os.environ.get("RAG_JUDGE_MODEL")),
            judge_timeout_seconds=parse_judge_timeout_seconds(
                os.environ.get("RAG_JUDGE_TIMEOUT_SECONDS")
            ),
            high_risk_keywords=parse_high_risk_keywords(os.environ.get("RAG_HIGH_RISK_KEYWORDS")),
        )
        gateway = ModelGateway(settings)
        chat = gateway.chat()
        judge_chat = gateway.chat(settings.judge_model) if settings.judge_model else None
        return chat, "", settings, judge_chat
    except (ModelGatewayError, ConfigError) as exc:
        return None, str(exc), None, None


def _disable_tracing() -> None:
    flag = os.environ.get("LANGSMITH_TRACING", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        os.environ["LANGSMITH_TRACING"] = "false"


def _default_summary(report: Path) -> Path | None:
    if report.name in {"before-fixed.md", "before-live.md"}:
        return report.parent / "before.md"
    if report.name in {"after-fixed.md", "after-live.md"}:
        return report.parent / "after.md"
    return None
