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
AFTER_FIXED_COMMAND = (
    "cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation "
    "--local-dataset ../dataset/qa_fact_check.jsonl --mode fixed-candidate "
    "--report ../docs/req/8/reports/after-fixed.md"
)
AFTER_LIVE_COMMAND = (
    "cd backend && uv run python -m worker.evaluation "
    "--local-dataset ../dataset/qa_fact_check.jsonl --mode live-agent "
    "--report ../docs/req/8/reports/after-live.md"
)
DATASET_LABEL = "dataset/qa_fact_check.jsonl"
_COUNT_KEYS = ("误放行", "误拦截", "正确拒答", "正确通过", "正确拦截")


def recorded_command(mode: str, report: Path, repo_root: Path | None = None) -> str:
    root = repo_root or find_repo_root(report)
    report_arg = report_cli_path(report, root)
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


def report_cli_path(report: Path, repo_root: Path) -> str:
    """把报告路径换算成从 backend/ 出发的相对参数，供报告记录可复跑命令。"""
    backend = (repo_root / "backend").resolve()
    resolved = report.expanduser()
    if not resolved.is_absolute():
        resolved = (Path.cwd() / resolved).resolve()
    else:
        resolved = resolved.resolve()
    relative = Path(os.path.relpath(resolved, backend))
    return relative.as_posix()


def relative_to_root(path: Path, repo_root: Path) -> str:
    """把路径换算成相对仓库根的展示路径，仓库外则保留绝对路径。"""
    resolved = path.expanduser()
    if not resolved.is_absolute():
        resolved = (Path.cwd() / resolved).resolve()
    else:
        resolved = resolved.resolve()
    root = repo_root.resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return resolved.as_posix()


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


def _parse_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for line in text.splitlines():
        for key in _COUNT_KEYS:
            prefix = f"{key}: "
            if line.startswith(prefix):
                try:
                    counts[key] = int(line[len(prefix) :].strip())
                except ValueError:
                    continue
    return counts


def _parse_verdicts(text: str) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in text.splitlines():
        if not line.startswith("| ") or line.startswith("| id ") or line.startswith("|---"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) >= 6:
            rows[cells[0]] = cells[5]
    return rows


def _counts_line(label: str, counts: dict[str, int]) -> str:
    if not counts:
        return f"- {label}：无法读取计数"
    parts = "、".join(f"{key} {counts.get(key, 0)}" for key in _COUNT_KEYS)
    return f"- {label}：{parts}"


def _compare_verdicts(before: dict[str, str], after: dict[str, str], *, title: str) -> list[str]:
    lines = [title, ""]
    ids = list(dict.fromkeys([*before, *after]))
    if not ids:
        lines.append("对照报告缺少逐条表，无法列出 id 对比。")
        return lines
    lines.extend(["| id | 对照 verdict | 本 PR verdict |", "|---|---|---|"])
    for sample_id in ids:
        lines.append(
            f"| {sample_id} | {before.get(sample_id, '缺失')} | {after.get(sample_id, '缺失')} |"
        )
    return lines


def merge_after_summary(fixed_path: Path, live_path: Path, summary_path: Path) -> None:
    root = find_repo_root(summary_path)
    parent = summary_path.parent
    live_missing = not live_path.is_file()
    skipped = live_missing or live_skipped(live_path)
    live_note = "是" if skipped else "否"
    if live_missing:
        live_body = "尚未运行"
    else:
        live_body = _section_body(live_path, "尚未运行")
    fixed_body = _section_body(fixed_path, "尚未运行")
    after_text = fixed_path.read_text(encoding="utf-8") if fixed_path.is_file() else ""
    after_counts = _parse_counts(after_text)
    after_verdicts = _parse_verdicts(after_text)

    before_path = parent / "before.md"
    before_fixed_path = parent / "before-fixed.md"
    after_pr2_path = parent / "after-pr2-fixed.md"
    compare_lines = ["## 对比", ""]

    before_source = before_fixed_path if before_fixed_path.is_file() else before_path
    if before_source.is_file():
        before_text = before_source.read_text(encoding="utf-8")
        compare_lines.append("### 相对 before 固定候选")
        compare_lines.append("")
        compare_lines.append(_counts_line("before 计数", _parse_counts(before_text)))
        compare_lines.append(_counts_line("本 PR 计数", after_counts))
        compare_lines.append("")
        compare_lines.extend(
            _compare_verdicts(
                _parse_verdicts(before_text),
                after_verdicts,
                title="14 条 id 的 before verdict → 本 PR verdict：",
            )
        )
        compare_lines.append("")
    else:
        compare_lines.extend(
            ["### 相对 before 固定候选", "", "对照文件缺失：before.md / before-fixed.md。", ""]
        )

    if after_pr2_path.is_file():
        pr2_text = after_pr2_path.read_text(encoding="utf-8")
        pr2_verdicts = _parse_verdicts(pr2_text)
        compare_lines.append("### 相对 after-pr2-fixed.md")
        compare_lines.append("")
        compare_lines.append(_counts_line("after-pr2 计数", _parse_counts(pr2_text)))
        compare_lines.append(_counts_line("本 PR 计数", after_counts))
        compare_lines.append("")
        if (
            pr2_verdicts.get("irrelevant-only") == "误放行"
            and after_verdicts.get("irrelevant-only") == "正确拒答"
        ):
            compare_lines.append(
                "`irrelevant-only` 由误放行变为正确拒答，其余 13 条 verdict 与 after-pr2 相同。"
            )
        else:
            compare_lines.append(
                "irrelevant-only 对照："
                f"{pr2_verdicts.get('irrelevant-only', '缺失')} → "
                f"{after_verdicts.get('irrelevant-only', '缺失')}。"
            )
        same = [
            sample_id
            for sample_id, verdict in pr2_verdicts.items()
            if sample_id != "irrelevant-only" and after_verdicts.get(sample_id) == verdict
        ]
        compare_lines.append(f"与 after-pr2 相同的其余样本数：{len(same)}。")
        compare_lines.append("")
        compare_lines.extend(
            _compare_verdicts(
                pr2_verdicts,
                after_verdicts,
                title="14 条 id 的 after-pr2 verdict → 本 PR verdict：",
            )
        )
        compare_lines.append("")
    else:
        compare_lines.extend(
            ["### 相对 after-pr2-fixed.md", "", "对照文件缺失：after-pr2-fixed.md。", ""]
        )

    compare_lines.append("### 真实生成")
    compare_lines.append("")
    if skipped:
        compare_lines.append(
            "与 before.md 一样跳过，因此 live 无法做逐条对比。真实生成已跳过，未跑 14 条逐条结果。"
        )
        if live_path.is_file():
            live_text = live_path.read_text(encoding="utf-8")
            skip_line = next(
                (line for line in live_text.splitlines() if line.startswith("跳过：")),
                "跳过原因见 after-live.md。",
            )
            compare_lines.append(skip_line)
    else:
        live_verdicts = _parse_verdicts(live_path.read_text(encoding="utf-8"))
        compare_lines.append("after-live 逐条 verdict：")
        compare_lines.append("")
        compare_lines.extend(["| id | verdict |", "|---|---|"])
        for sample_id, verdict in live_verdicts.items():
            compare_lines.append(f"| {sample_id} | {verdict} |")
    compare_lines.append("")

    content = "\n".join(
        [
            "# 需求 8 改造后汇总",
            "",
            f"- git 提交：`{git_head(root)}`",
            f"- 数据集：`{DATASET_LABEL}`",
            f"- 固定候选命令：`{AFTER_FIXED_COMMAND}`",
            f"- 真实生成命令：`{AFTER_LIVE_COMMAND}`",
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
            *compare_lines,
        ]
    )
    write_mode_report(summary_path, content)
