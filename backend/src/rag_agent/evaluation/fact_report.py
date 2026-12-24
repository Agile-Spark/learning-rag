"""事实核验 Markdown 报告与 before.md 汇总。"""

from __future__ import annotations

import os
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from rag_agent.evaluation.fact_runtime import SampleRun
from rag_agent.evaluation.fact_samples import FactSample
from rag_agent.evaluation.fact_verdict import (
    VERDICT_BLOCK,
    VERDICT_FALSE_ALLOW,
    VERDICT_FALSE_BLOCK,
    VERDICT_PASS,
    VERDICT_REFUSE,
)

FIXED_COMMAND = (
    "cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation "
    "--local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate "
    "--report ../docs/req/8/reports/before-fixed.md"
)
LIVE_COMMAND = (
    "cd backend && uv run python -m worker.evaluation "
    "--local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent "
    "--report ../docs/req/8/reports/before-live.md"
)
DATASET_LABEL = "dataset/qa_fact_check.jsonl"


def recorded_command(mode: str, report: Path, repo_root: Path | None = None) -> str:
    root = repo_root or find_repo_root(report)
    report_arg = _report_cli_path(report, root)
    if mode == "fixed-candidate":
        return (
            "cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation "
            f"--local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate "
            f"--report {report_arg}"
        )
    return (
        "cd backend && uv run python -m worker.evaluation "
        f"--local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent "
        f"--report {report_arg}"
    )


def _report_cli_path(report: Path, repo_root: Path) -> str:
    backend = (repo_root / "backend").resolve()
    resolved = report.expanduser()
    if not resolved.is_absolute():
        resolved = (Path.cwd() / resolved).resolve()
    else:
        resolved = resolved.resolve()
    relative = Path(os.path.relpath(resolved, backend))
    return relative.as_posix()


@dataclass
class SampleRow:
    sample: FactSample
    run: SampleRun
    verdict: str


def git_head(repo_root: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return "unknown"
    sha = result.stdout.strip()
    return sha if result.returncode == 0 and sha else "unknown"


def find_repo_root(start: Path) -> Path:
    current = start.resolve()
    for candidate in [current, *current.parents]:
        if (candidate / "dataset").is_dir() and (candidate / "backend").is_dir():
            return candidate
    return current


def answer_summary(answer: str, limit: int = 80) -> str:
    text = " ".join(answer.split())
    if len(text) <= limit:
        return text
    return text[:limit]


def _validation_cell(validation: dict) -> str:
    return (
        f"passed={validation.get('passed')}; "
        f"issues={validation.get('issues', [])}; "
        f"warnings={validation.get('warnings', [])}; "
        f"fallback={validation.get('fallback', False)}"
    )


def render_mode_report(
    *,
    mode: str,
    command: str,
    rows: list[SampleRow],
    skipped: bool = False,
    skip_reason: str = "",
    repo_root: Path | None = None,
) -> str:
    root = repo_root or find_repo_root(Path.cwd())
    title = "固定候选" if mode == "fixed-candidate" else "真实生成"
    lines = [
        f"# {title}",
        "",
        f"- git 提交：`{git_head(root)}`",
        f"- 数据集：`{DATASET_LABEL}`",
        f"- 完整命令：`{command}`",
        "",
    ]
    if skipped:
        lines.extend([f"跳过：{skip_reason}", ""])
        return "\n".join(lines)
    counts = Counter(row.verdict for row in rows)
    lines.extend(
        [
            f"误放行: {counts[VERDICT_FALSE_ALLOW]}",
            f"误拦截: {counts[VERDICT_FALSE_BLOCK]}",
            f"正确拒答: {counts[VERDICT_REFUSE]}",
            f"正确通过: {counts[VERDICT_PASS]}",
            f"正确拦截: {counts[VERDICT_BLOCK]}",
            "",
            "| id | category | 预期 | 实际正文摘要 | validation | verdict |",
            "|---|---|---|---|---|---|",
        ]
    )
    for row in rows:
        summary = answer_summary(row.run.answer).replace("|", "\\|")
        validation = _validation_cell(row.run.validation).replace("|", "\\|")
        lines.append(
            f"| {row.sample.id} | {row.sample.category} | {row.sample.expected.outcome} | "
            f"{summary} | {validation} | {row.verdict} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_mode_report(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _section_body(path: Path, missing: str) -> str:
    if not path.is_file():
        return missing
    text = path.read_text(encoding="utf-8").strip()
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
        while lines and not lines[0].strip():
            lines = lines[1:]
    return "\n".join(lines).strip() or missing


def live_skipped(path: Path) -> bool:
    if not path.is_file():
        return True
    text = path.read_text(encoding="utf-8")
    return "跳过：" in text or "尚未运行" in text


def merge_before_summary(fixed_path: Path, live_path: Path, summary_path: Path) -> None:
    root = find_repo_root(summary_path)
    live_missing = not live_path.is_file()
    skipped = live_missing or live_skipped(live_path)
    live_note = "是" if skipped else "否"
    if live_missing:
        live_body = "尚未运行"
    else:
        live_body = _section_body(live_path, "尚未运行")
    fixed_body = _section_body(fixed_path, "尚未运行")
    content = "\n".join(
        [
            "# 需求 8 改造前基线",
            "",
            f"- git 提交：`{git_head(root)}`",
            f"- 数据集：`{DATASET_LABEL}`",
            f"- 固定候选命令：`{FIXED_COMMAND}`",
            f"- 真实生成命令：`{LIVE_COMMAND}`",
            f"- 是否跳过真实生成：{live_note}",
            "",
            "## 固定候选",
            "",
            fixed_body,
            "",
            "## 真实生成",
            "",
            live_body,
            "",
        ]
    )
    write_mode_report(summary_path, content)
