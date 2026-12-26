"""多分支问答质量基线：强制 standard / adaptive / agentic，逐样本记录并支持离线核对。

基线固定候选答案，只让三条流水线真实执行路由、取证、生成与校验；报告记录生成时间、
git 提交、配置版本、数据集版本、运行命令与逐样本规则得分。复跑核对命令写独立的
`*-rerun.md` / `*-rerun.json`，再与基线 JSON 比较，绝不覆盖被对照的基线文件；
差异按分支与样本 id 定位。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rag_agent.agent.planning.prompts import AGENTIC_SYSTEM, FAST_ROUTE_SYSTEM, PLAN_SYSTEM
from rag_agent.agent.planning.types import MODES
from rag_agent.evaluation.fact_report import (
    answer_summary,
    git_head,
    relative_to_root,
    report_cli_path,
)
from rag_agent.evaluation.fact_runtime import (
    FIXED_JUDGE_VERDICTS,
    FixedCandidateChat,
    SampleRun,
    arun_sample,
    build_offline_runtime,
    offline_settings,
)
from rag_agent.evaluation.fact_samples import FactSample
from rag_agent.evaluation.fact_verdict import (
    VERDICT_BLOCK,
    VERDICT_FALSE_ALLOW,
    VERDICT_FALSE_BLOCK,
    VERDICT_PASS,
    VERDICT_REFUSE,
    judge_verdict,
)
from rag_agent.evaluation.rules import (
    DELIVERY_ANSWER,
    DELIVERY_CLARIFICATION,
    DELIVERY_EMPTY,
    DELIVERY_ERROR,
    DELIVERY_FALLBACK,
    DELIVERY_REFUSAL,
    answered,
    clarified,
    delivery_kind,
    has_citation,
    refused,
    validation_passed,
)
from rag_agent.model_gateway.chat import AsyncChatStream, ChatClient, ChatStream
from rag_agent.models.schemas import ChatMessage, ChatResult, Usage
from rag_agent.rag.generation.semantic_judge import JUDGE_MARKER

SCHEMA_VERSION = 1
BRANCHES = MODES
VERDICT_ORDER = (
    VERDICT_FALSE_ALLOW,
    VERDICT_FALSE_BLOCK,
    VERDICT_REFUSE,
    VERDICT_PASS,
    VERDICT_BLOCK,
)
COMPARE_FIELDS = ("actual_mode", "delivery", "verdict")
DATASET_LABEL = "dataset/qa_fact_check.jsonl"


def branch_result(payload: dict[str, Any]) -> ChatResult:
    return ChatResult(
        text=json.dumps(payload, ensure_ascii=False),
        model="branch-forced",
        usage=Usage(8, 4, 12),
    )


def question_from_messages(messages: list[ChatMessage]) -> str:
    """从规划 / 取证提示词的 user 消息里取回当前问题。"""
    for message in reversed(messages):
        if message.role != "user":
            continue
        text = message.content
        marker = "当前问题："
        start = text.find(marker)
        if start >= 0:
            text = text[start + len(marker) :]
        return text.split("\n\n已有观察：")[0].strip()
    return ""


class BranchForcedChat:
    """把快路由与规划固定到指定分支，作答与裁判交给底层聊天客户端。

    只影响评测进程：真实问答仍由 `deps.chat` 生成，固定候选模式注入候选答案。
    """

    def __init__(self, base: ChatClient, branch: str) -> None:
        if branch not in BRANCHES:
            raise ValueError(f"未知分支：{branch}")
        self._base = base
        self.branch = branch
        self.agentic_tool_calls = 0

    def _plan(self, question: str) -> dict[str, Any]:
        is_agentic = self.branch == "agentic"
        return {
            "rewritten_query": question,
            "task": "lookup",
            "targets": [],
            "scope": {"category": "", "title_keywords": []},
            "constraints": [],
            "evidence_kind": "passages",
            "signals": {
                "multi_doc": False,
                "multi_condition": False,
                "depends_on_history": False,
                "underspecified": False,
                "needs_iteration": is_agentic,
            },
            "mode": self.branch,
            "actions": [{"id": "a1", "type": "search_passages", "query": question, "titles": []}],
        }

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        if (result := self._forced_result(messages)) is not None:
            return result
        return self._base.complete(
            messages, temperature=temperature, max_tokens=max_tokens, timeout=timeout
        )

    async def acomplete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        if (result := self._forced_result(messages)) is not None:
            return result
        return await self._base.acomplete(
            messages, temperature=temperature, max_tokens=max_tokens, timeout=timeout
        )

    def _forced_result(self, messages: list[ChatMessage]) -> ChatResult | None:
        if any(JUDGE_MARKER in message.content for message in messages):
            return None
        system = messages[0].content if messages else ""
        question = question_from_messages(messages)
        if system == FAST_ROUTE_SYSTEM:
            return branch_result({"intent": "knowledge_qa", "needs_plan": True})
        if system == PLAN_SYSTEM:
            return branch_result(self._plan(question))
        if system == AGENTIC_SYSTEM:
            self.agentic_tool_calls += 1
            if self.agentic_tool_calls == 1:
                return branch_result(
                    {
                        "action": "tool",
                        "name": "search_passages",
                        "query": question,
                        "titles": [],
                    }
                )
            return branch_result({"action": "finish"})
        return None

    def stream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatStream:
        return self._base.stream(messages, temperature=temperature, max_tokens=max_tokens)

    def astream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncChatStream:
        return self._base.astream(messages, temperature=temperature, max_tokens=max_tokens)


@dataclass(frozen=True)
class BaselineRow:
    sample_id: str
    category: str
    expected_outcome: str
    actual_mode: str
    delivery: str
    rules: dict[str, int]
    verdict: str
    latency_ms: int
    answer_summary: str
    validation_issues: list[str]
    error: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "category": self.category,
            "expected_outcome": self.expected_outcome,
            "actual_mode": self.actual_mode,
            "delivery": self.delivery,
            "rules": dict(self.rules),
            "verdict": self.verdict,
            "latency_ms": self.latency_ms,
            "answer_summary": self.answer_summary,
            "validation_issues": list(self.validation_issues),
            "error": self.error,
        }


def _rule_value(score: Any) -> int:
    return int(score.score or 0)


def build_row(sample: FactSample, run: SampleRun) -> BaselineRow:
    delivery = delivery_kind(run.answer, run.error)
    rules = {
        "answered": _rule_value(answered(run.answer, run.error)),
        "refused": _rule_value(refused(run.answer, run.error)),
        "clarified": _rule_value(clarified(run.answer, run.error)),
        "has_citation": _rule_value(has_citation(run.citations)),
        "validation_passed": _rule_value(validation_passed(run.validation)),
    }
    return BaselineRow(
        sample_id=sample.id,
        category=sample.category,
        expected_outcome=sample.expected.outcome,
        actual_mode=run.mode or "unknown",
        delivery=delivery,
        rules=rules,
        verdict=judge_verdict(sample, run),
        latency_ms=run.latency_ms,
        answer_summary=answer_summary(run.answer),
        validation_issues=list(run.validation.get("issues") or []),
        error=run.error,
    )


async def arun_branch(samples: list[FactSample], *, branch: str) -> list[BaselineRow]:
    """在固定候选答案上强制走一条分支，逐样本返回规则得分。"""
    if branch not in BRANCHES:
        raise ValueError(f"未知分支：{branch}")
    rows: list[BaselineRow] = []
    for sample in samples:
        base = FixedCandidateChat(
            sample.candidate_answer,
            judge_verdict=FIXED_JUDGE_VERDICTS.get(sample.id, "supported"),
            sample_id=sample.id,
        )
        chat = BranchForcedChat(base, branch)
        runtime = build_offline_runtime(sample, mode=branch, chat=chat, judge_chat=chat)
        run = await arun_sample(runtime, sample)
        rows.append(build_row(sample, run))
    return rows


def _percentile(values: list[int], ratio: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = max(0, math.ceil(ratio * len(ordered)) - 1)
    return ordered[min(index, len(ordered) - 1)]


def summarize_rows(rows: list[BaselineRow]) -> dict[str, Any]:
    deliveries = Counter(row.delivery for row in rows)
    verdicts = Counter(row.verdict for row in rows)
    latencies = [row.latency_ms for row in rows]
    modes = Counter(row.actual_mode for row in rows)
    return {
        "samples": len(rows),
        "answered": deliveries[DELIVERY_ANSWER],
        "refused": deliveries[DELIVERY_REFUSAL],
        "clarified": deliveries[DELIVERY_CLARIFICATION],
        "fallback": deliveries[DELIVERY_FALLBACK],
        "empty": deliveries[DELIVERY_EMPTY],
        "errors": deliveries[DELIVERY_ERROR],
        "verdicts": {key: verdicts.get(key, 0) for key in VERDICT_ORDER},
        "latency_ms": {
            "p50": _percentile(latencies, 0.50),
            "p95": _percentile(latencies, 0.95),
            "max": max(latencies) if latencies else 0,
        },
        "modes_executed": dict(sorted(modes.items())),
    }


def dataset_version(dataset: Path) -> dict[str, Any]:
    payload = dataset.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    return {
        "sha256": digest,
        "version": f"sha256:{digest[:16]}",
        "sample_count": sum(1 for line in payload.decode("utf-8").splitlines() if line.strip()),
    }


def baseline_config() -> dict[str, Any]:
    settings = offline_settings()
    return {
        "mode": "multi-branch",
        "answer_source": "fixed-candidate",
        "chat_model": "fixed-candidate",
        "judge_model": "fixed-candidate",
        "agent_rerank": bool(settings.agent_rerank),
        "agent_evidence_threshold": settings.agent_evidence_threshold,
        "branches": list(BRANCHES),
    }


def config_version(config: dict[str, Any]) -> str:
    payload = json.dumps(config, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return f"cfg-{digest[:12]}"


def build_manifest(
    *,
    branch_rows: dict[str, list[BaselineRow]],
    dataset: Path,
    repo_root: Path,
    command: str,
    rerun_command: str,
    manifest_path: str,
    generated_at: str | None = None,
) -> dict[str, Any]:
    config = baseline_config()
    version = dataset_version(dataset)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": generated_at or datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": git_head(repo_root),
        "dataset": {"path": relative_to_root(dataset, repo_root), **version},
        "config": {**config, "id": config_version(config)},
        "command": command,
        "rerun_command": rerun_command,
        "manifest_path": manifest_path,
        "branches": {
            branch: {
                "samples": [row.as_dict() for row in rows],
                "counts": summarize_rows(rows),
            }
            for branch, rows in branch_rows.items()
        },
    }


def recorded_baseline_command(report: Path, repo_root: Path) -> str:
    report_arg = report_cli_path(report, repo_root)
    return (
        "cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation "
        f"--local-dataset ../{DATASET_LABEL} --mode multi-branch --report {report_arg}"
    )


def rerun_report_path(report: Path) -> Path:
    """复跑写独立报告，避免覆盖已提交的基线产物。"""
    return report.with_name(f"{report.stem}-rerun{report.suffix}")


def recorded_rerun_command(report: Path, repo_root: Path) -> str:
    report_arg = report_cli_path(rerun_report_path(report), repo_root)
    compare_arg = report_cli_path(manifest_path(report), repo_root)
    return (
        "cd backend && env -u LANGSMITH_API_KEY uv run python -m worker.evaluation "
        f"--local-dataset ../{DATASET_LABEL} --mode multi-branch "
        f"--report {report_arg} --compare {compare_arg}"
    )


def manifest_path(report: Path) -> Path:
    return report.with_suffix(".json")


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_manifest(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _format_config_value(value: Any) -> str:
    if isinstance(value, list):
        return "/".join(str(item) for item in value)
    return str(value)


def render_baseline_report(manifest: dict[str, Any]) -> str:
    config = manifest["config"]
    dataset = manifest["dataset"]
    config_items = "；".join(
        f"{key}={_format_config_value(value)}" for key, value in config.items() if key != "id"
    )
    lines = [
        "# 多分支问答质量基线",
        "",
        f"- 生成时间：`{manifest['generated_at']}`",
        f"- git 提交：`{manifest['commit']}`",
        f"- 配置版本：`{config['id']}`（{config_items}）",
        f"- 数据集：`{dataset['path']}`（`{dataset['version']}`，{dataset['sample_count']} 条）",
        f"- 完整命令：`{manifest['command']}`",
        f"- 复跑核对命令：`{manifest['rerun_command']}`",
        f"- 机器可读结果：`{manifest['manifest_path']}`",
        "",
        "## 汇总",
        "",
        "| 分支 | 样本 | 成功回答 | 拒答 | 澄清 | 兜底 | 错误 | 误放行 | 误拦截 "
        "| 正确拒答 | 正确通过 | 正确拦截 | 延迟 P50(ms) | 延迟 P95(ms) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for branch in BRANCHES:
        section = manifest["branches"].get(branch)
        if section is None:
            lines.append(f"| {branch} | 缺失 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |")
            continue
        counts = section["counts"]
        verdicts = counts["verdicts"]
        latency = counts["latency_ms"]
        errors = counts["errors"] + counts["empty"]
        lines.append(
            f"| {branch} | {counts['samples']} | {counts['answered']} | {counts['refused']} "
            f"| {counts['clarified']} | {counts['fallback']} | {errors} "
            f"| {verdicts[VERDICT_FALSE_ALLOW]} | {verdicts[VERDICT_FALSE_BLOCK]} "
            f"| {verdicts[VERDICT_REFUSE]} | {verdicts[VERDICT_PASS]} "
            f"| {verdicts[VERDICT_BLOCK]} | {latency['p50']} | {latency['p95']} |"
        )
    lines.extend(["", "## 分支覆盖", "", "| 分支 | 实际执行分支 |", "|---|---|"])
    mismatches: list[str] = []
    for branch in BRANCHES:
        section = manifest["branches"].get(branch)
        if section is None:
            lines.append(f"| {branch} | 未执行 |")
            mismatches.append(f"{branch} 未执行")
            continue
        executed = section["counts"]["modes_executed"]
        rendered = "、".join(f"{mode}={count}" for mode, count in executed.items()) or "无"
        lines.append(f"| {branch} | {rendered} |")
        if set(executed) != {branch}:
            mismatches.append(f"{branch} 实际执行 {rendered}")
    if mismatches:
        lines.extend(["", f"分支覆盖异常：{'；'.join(mismatches)}。"])
    else:
        lines.extend(["", "三条流水线均按强制分支执行，覆盖 standard / adaptive / agentic。"])

    lines.extend(["", "## 逐样本结果"])
    for branch in BRANCHES:
        section = manifest["branches"].get(branch)
        if section is None:
            continue
        lines.extend(
            [
                "",
                f"### {branch}",
                "",
                "| id | category | 预期 | 实际分支 | 交付 | answered | refused | clarified "
                "| has_citation | validation_passed | verdict | 延迟(ms) | 答案摘要 |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
            ]
        )
        for row in section["samples"]:
            rules = row["rules"]
            summary = str(row["answer_summary"]).replace("|", "\\|")
            lines.append(
                f"| {row['sample_id']} | {row['category']} | {row['expected_outcome']} "
                f"| {row['actual_mode']} | {row['delivery']} | {rules['answered']} "
                f"| {rules['refused']} | {rules['clarified']} | {rules['has_citation']} "
                f"| {rules['validation_passed']} | {row['verdict']} "
                f"| {row['latency_ms']} | {summary} |"
            )
    lines.extend(
        [
            "",
            "## 说明",
            "",
            "成功回答只统计真正给出答案的样本：标准拒答、抽取式兜底、空回复与问答错误都不算成功回答，"
            "分别计入拒答、兜底、错误。澄清按「请补充 / 请说明」类问句单独计量。",
            "",
            "基线固定候选答案，只验证三条流水线的路由、取证、生成与校验是否正常执行；"
            "用上面的复跑核对命令另写 `*-rerun.md` / `*-rerun.json` 并与基线 JSON 比较，"
            "不会覆盖本报告与基线数据；差异会按分支与样本 id 列出。",
            "",
        ]
    )
    return "\n".join(lines)


@dataclass(frozen=True)
class RuleDiff:
    branch: str
    sample_id: str
    field: str
    baseline: Any
    current: Any


def _rows_by_id(section: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not section:
        return {}
    return {str(row["sample_id"]): row for row in section.get("samples") or []}


def compare_manifests(baseline: dict[str, Any], current: dict[str, Any]) -> list[RuleDiff]:
    """只比较规则得分、交付类型、实际分支与 verdict；延迟与答案正文不参与。"""
    diffs: list[RuleDiff] = []
    base_branches = baseline.get("branches") or {}
    current_branches = current.get("branches") or {}
    for branch in BRANCHES:
        base_rows = _rows_by_id(base_branches.get(branch))
        current_rows = _rows_by_id(current_branches.get(branch))
        for sample_id in sorted(set(base_rows) | set(current_rows)):
            if sample_id not in base_rows or sample_id not in current_rows:
                diffs.append(
                    RuleDiff(
                        branch,
                        sample_id,
                        "sample",
                        "存在" if sample_id in base_rows else "缺失",
                        "存在" if sample_id in current_rows else "缺失",
                    )
                )
                continue
            base_row = base_rows[sample_id]
            current_row = current_rows[sample_id]
            for field in COMPARE_FIELDS:
                if base_row.get(field) != current_row.get(field):
                    diffs.append(
                        RuleDiff(
                            branch,
                            sample_id,
                            field,
                            base_row.get(field),
                            current_row.get(field),
                        )
                    )
            base_rules = base_row.get("rules") or {}
            current_rules = current_row.get("rules") or {}
            for field in sorted(set(base_rules) | set(current_rules)):
                if base_rules.get(field) != current_rules.get(field):
                    diffs.append(
                        RuleDiff(
                            branch,
                            sample_id,
                            f"rules.{field}",
                            base_rules.get(field),
                            current_rules.get(field),
                        )
                    )
    return diffs


def format_diffs(diffs: list[RuleDiff]) -> str:
    lines = ["| 分支 | 样本 | 字段 | 基线 | 本次 |", "|---|---|---|---|---|"]
    for diff in diffs:
        lines.append(
            f"| {diff.branch} | {diff.sample_id} | {diff.field} "
            f"| {diff.baseline} | {diff.current} |"
        )
    return "\n".join(lines)


def compare_notes(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    notes: list[str] = []
    base_commit = str(baseline.get("commit", ""))
    current_commit = str(current.get("commit", ""))
    if base_commit != current_commit:
        notes.append(f"提交不同：基线 {base_commit}，本次 {current_commit}。")
    base_config = str((baseline.get("config") or {}).get("id", ""))
    current_config = str((current.get("config") or {}).get("id", ""))
    if base_config and current_config and base_config != current_config:
        notes.append(f"配置版本不同：基线 {base_config}，本次 {current_config}。")
    base_dataset = str((baseline.get("dataset") or {}).get("version", ""))
    current_dataset = str((current.get("dataset") or {}).get("version", ""))
    if base_dataset and current_dataset and base_dataset != current_dataset:
        notes.append(f"数据集版本不同：基线 {base_dataset}，本次 {current_dataset}。")
    return notes


def compare_with_file(
    baseline_path: Path, current: dict[str, Any]
) -> tuple[list[RuleDiff], list[str]]:
    baseline = load_manifest(baseline_path)
    return compare_manifests(baseline, current), compare_notes(baseline, current)
