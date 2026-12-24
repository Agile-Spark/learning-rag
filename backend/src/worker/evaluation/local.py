"""本地 JSONL 事实核验：固定候选与可选真实生成，不访问 LangSmith。"""

from __future__ import annotations

import logging
import os
from dataclasses import replace
from pathlib import Path

from dotenv import load_dotenv

from rag_agent.config import DEFAULT_CHAT_MODEL, ConfigError
from rag_agent.config.settings import resolve_env_file
from rag_agent.evaluation.fact_report import (
    FIXED_COMMAND,
    LIVE_COMMAND,
    SampleRow,
    find_repo_root,
    merge_before_summary,
    render_mode_report,
    write_mode_report,
)
from rag_agent.evaluation.fact_runtime import (
    FixedCandidateChat,
    build_offline_runtime,
    offline_settings,
    run_sample,
)
from rag_agent.evaluation.fact_samples import FactSample, FactSampleError, load_fact_samples
from rag_agent.evaluation.fact_verdict import judge_verdict
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.client import ModelGateway
from rag_agent.model_gateway.exceptions import ModelUnavailableError

logger = logging.getLogger(__name__)


def run_local(*, dataset: Path, mode: str, report: Path, summary: Path | None) -> int:
    _disable_tracing()
    try:
        samples = load_fact_samples(dataset)
    except FactSampleError as exc:
        logger.error("%s", exc)
        return 1

    command = FIXED_COMMAND if mode == "fixed-candidate" else LIVE_COMMAND
    repo_root = find_repo_root(dataset)
    skipped = False
    skip_reason = ""
    rows: list[SampleRow] = []

    if mode == "live-agent":
        chat, skip_reason = _live_chat()
        if chat is None:
            skipped = True
            logger.info("真实生成跳过：%s", skip_reason)
        else:
            rows = _run_samples(samples, mode=mode, chat=chat)
    else:
        rows = _run_fixed(samples)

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
        merge_before_summary(parent / "before-fixed.md", parent / "before-live.md", summary_path)
    return 0


def _run_fixed(samples: list[FactSample]) -> list[SampleRow]:
    rows: list[SampleRow] = []
    for sample in samples:
        chat = FixedCandidateChat(sample.candidate_answer)
        runtime = build_offline_runtime(sample, mode="fixed-candidate", chat=chat)
        run = run_sample(runtime, sample)
        rows.append(SampleRow(sample=sample, run=run, verdict=judge_verdict(sample, run)))
    return rows


def _run_samples(samples: list[FactSample], *, mode: str, chat: ChatClient) -> list[SampleRow]:
    rows: list[SampleRow] = []
    for sample in samples:
        runtime = build_offline_runtime(sample, mode=mode, chat=chat)
        run = run_sample(runtime, sample)
        rows.append(SampleRow(sample=sample, run=run, verdict=judge_verdict(sample, run)))
    return rows


def _live_chat() -> tuple[ChatClient | None, str]:
    env_file = resolve_env_file()
    if env_file:
        load_dotenv(env_file)
    raw = os.environ.get("RAG_MODEL_CONFIG", "").strip()
    if not raw:
        return None, "未配置 RAG_MODEL_CONFIG"
    path = Path(raw).expanduser()
    if not path.is_file():
        return None, f"RAG_MODEL_CONFIG 指向的文件不存在：{path}"
    chat_model = os.environ.get("RAG_CHAT_MODEL", "").strip() or DEFAULT_CHAT_MODEL
    settings = replace(offline_settings(), model_config_path=path, chat_model=chat_model)
    try:
        return ModelGateway(settings).chat(), ""
    except (ModelUnavailableError, ConfigError) as exc:
        return None, str(exc)


def _disable_tracing() -> None:
    flag = os.environ.get("LANGSMITH_TRACING", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        os.environ["LANGSMITH_TRACING"] = "false"


def _default_summary(report: Path) -> Path | None:
    if report.name in {"before-fixed.md", "before-live.md"}:
        return report.parent / "before.md"
    return None
