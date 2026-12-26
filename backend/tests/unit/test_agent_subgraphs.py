"""Agentic 与 Adaptive 隔离子图独立单测：直接 compile 后 invoke/stream。"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime
from tests.support.fake_agent import FakeChat, make_deps, make_hit, unavailable

from api.admin.public import project_trace
from rag_agent.agent.graphs.adaptive import build_adaptive_graph
from rag_agent.agent.graphs.agentic import build_agentic_graph
from rag_agent.agent.nodes import agentic as agentic_nodes
from rag_agent.agent.nodes.agentic import (
    STOP_DUPLICATES,
    STOP_FINISH,
    STOP_MAX_ITERS,
    STOP_MAX_TOOLS,
    STOP_TIMEOUT,
    STOP_TOOL_ERROR,
)
from rag_agent.agent.planning.prompts import AGENTIC_SYSTEM
from rag_agent.agent.planning.validate import validate_plan
from rag_agent.agent.runtime import GRAPH_MAX_CONCURRENCY
from rag_agent.agent.tools import actions as action_tools

QUESTION = "迟到怎么处理？"
HIT_TEXT = "迟到超过30分钟按旷工半天处理。"
RECURSION_LIMIT = 64


def _hit(chunk_id: str, *, vector: float = 0.9, text: str = HIT_TEXT) -> dict[str, Any]:
    hit = make_hit(1, vector=vector, bm25=None, text=text)
    hit["chunk_id"] = chunk_id
    hit["doc_id"] = chunk_id.split(":")[0]
    hit["title"] = f"制度{hit['doc_id']}"
    return hit


class ScriptedSearch:
    """按查询脚本返回命中或抛异常；可记录并发峰值与完成顺序。"""

    def __init__(
        self,
        script: dict[str, list[Any]] | None = None,
        *,
        default: list[dict[str, Any]] | None = None,
        delays: dict[str, float] | None = None,
    ) -> None:
        self._script = {key: list(steps) for key, steps in (script or {}).items()}
        self._default = list(default or [])
        self._delays = dict(delays or {})
        self._lock = threading.Lock()
        self.calls: list[str] = []
        self.completed: list[str] = []
        self.active = 0
        self.peak = 0

    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        with self._lock:
            self.calls.append(query)
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            delay = self._delays.get(query, 0.0)
            if delay:
                time.sleep(delay)
            with self._lock:
                steps = self._script.get(query)
                outcome = steps.pop(0) if steps else self._default
                self.completed.append(query)
            if isinstance(outcome, Exception):
                raise outcome
            return [dict(hit) for hit in outcome]
        finally:
            with self._lock:
                self.active -= 1

    def sparse(self, query: str, top_k: int) -> list[dict[str, Any]]:
        return []


class AgenticErrorChat(FakeChat):
    def complete(self, messages, **kwargs):  # type: ignore[override]
        if messages and messages[0].content == AGENTIC_SYSTEM:
            raise unavailable()
        return super().complete(messages, **kwargs)


def _agentic_input(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "question": QUESTION,
        "rewritten_query": "",
        "category": "",
        "need": {},
        "messages": [HumanMessage(QUESTION)],
    }
    state.update(overrides)
    return state


async def _run_agentic(deps: Any, state: dict[str, Any] | None = None) -> dict[str, Any]:
    graph = build_agentic_graph()
    return await graph.ainvoke(
        state or _agentic_input(),
        context=deps,
        config={"recursion_limit": RECURSION_LIMIT},
    )


async def _run_adaptive(
    deps: Any,
    actions: list[dict[str, Any]],
    *,
    question: str = QUESTION,
    rewritten_query: str = "",
    need: dict[str, Any] | None = None,
    category: str = "",
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    graph = build_adaptive_graph()
    state = {
        "question": question,
        "rewritten_query": rewritten_query,
        "category": category,
        "need": need or {},
        "actions": actions,
    }
    merged_config = {"recursion_limit": RECURSION_LIMIT, **(config or {})}
    return await graph.ainvoke(state, context=deps, config=merged_config)


def _nodes(output: dict[str, Any]) -> list[str]:
    return [record["node"] for record in output["trace"]]


def _decide_stops(output: dict[str, Any]) -> list[str]:
    return [
        record["summary"].get("stop_reason", "")
        for record in output["trace"]
        if record["node"] == "agentic_decide"
    ]


def _usage_total(records: list[dict[str, Any]]) -> int:
    return sum(int(record.get("usage", {}).get("total_tokens", 0)) for record in records)


def _stable_output(output: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(json.dumps(output, sort_keys=True, default=str))
    for record in payload.get("trace", []):
        record.pop("duration_ms", None)
    return payload


# ---- Agentic 子图 ----


async def test_agentic_finish_path_records_decide_and_audit(tmp_path: Path) -> None:
    chat = FakeChat(agentic=[{"action": "finish"}])
    deps = make_deps(tmp_path, chat=chat)
    output = await _run_agentic(deps)

    assert _nodes(output) == ["agentic_decide", "agentic_audit"]
    assert _decide_stops(output) == [STOP_FINISH]
    assert output["next_action"] == "refuse"
    assert output["fixed_reply"] == "no_evidence"
    assert output["evidence_sufficient"] is False
    decide = output["trace"][0]
    assert decide["status"] == "ok" and decide["usage"]["total_tokens"] == 16
    assert len(chat.complete_calls) == 1


async def test_agentic_multi_round_usage_sums_all_model_calls(tmp_path: Path) -> None:
    hits = [_hit("doc1:0"), _hit("doc1:0"), _hit("doc2:0")]
    search = ScriptedSearch(script={"考勤审批": [hits]})
    chat = FakeChat(
        agentic=[
            {"action": "tool", "name": "search_passages", "query": "考勤审批"},
            {"action": "finish"},
        ]
    )
    deps = make_deps(tmp_path, chat=chat, search=search)
    output = await _run_agentic(deps)

    assert _nodes(output) == ["agentic_decide", "agentic_tool", "agentic_decide", "agentic_audit"]
    decides = [r for r in output["trace"] if r["node"] == "agentic_decide"]
    assert len(decides) == 2
    assert all(r["usage"]["total_tokens"] == 16 for r in decides)
    assert [r["summary"]["tool_calls"] for r in decides] == [1, 1]
    assert _usage_total(output["trace"]) == 32 == len(chat.complete_calls) * 16
    assert [hit["chunk_id"] for hit in output["reranked_results"]] == ["doc1:0", "doc2:0"]
    assert search.calls == ["考勤审批"]
    assert output["next_action"] == "continue" and output["evidence_sufficient"] is True


async def test_agentic_iteration_budget_exhausted(tmp_path: Path) -> None:
    decisions = [
        {"action": "tool", "name": "search_passages", "query": f"查询{i}"} for i in range(5)
    ]
    search = ScriptedSearch(default=[_hit("doc1:0")])
    chat = FakeChat(agentic=decisions)
    deps = make_deps(tmp_path, chat=chat, search=search)
    output = await _run_agentic(deps)

    nodes = _nodes(output)
    assert nodes.count("agentic_decide") == 6
    assert nodes.count("agentic_tool") == 5
    assert nodes.count("agentic_audit") == 1
    assert _decide_stops(output) == ["", "", "", "", "", STOP_MAX_ITERS]
    assert _usage_total(output["trace"]) == 5 * 16
    assert len(chat.complete_calls) == 5 and len(search.calls) == 5


async def test_agentic_tool_budget_exhausted(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(agentic_nodes, "MAX_AGENTIC_TOOLS", 1)
    search = ScriptedSearch(default=[_hit("doc1:0")])
    chat = FakeChat(
        agentic=[
            {"action": "tool", "name": "search_passages", "query": "查询1"},
            {"action": "tool", "name": "search_passages", "query": "查询2"},
        ]
    )
    deps = make_deps(tmp_path, chat=chat, search=search)
    output = await _run_agentic(deps)

    assert _nodes(output) == ["agentic_decide", "agentic_tool", "agentic_decide", "agentic_audit"]
    assert _decide_stops(output) == ["", STOP_MAX_TOOLS]
    assert _usage_total(output["trace"]) == 32
    assert search.calls == ["查询1"] and len(chat.complete_calls) == 2


async def test_agentic_consecutive_duplicate_actions(tmp_path: Path) -> None:
    duplicate = {"action": "tool", "name": "search_passages", "query": "重复查询"}
    search = ScriptedSearch(default=[_hit("doc1:0")])
    chat = FakeChat(agentic=[duplicate, duplicate, duplicate])
    deps = make_deps(tmp_path, chat=chat, search=search)
    output = await _run_agentic(deps)

    assert _nodes(output) == [
        "agentic_decide",
        "agentic_tool",
        "agentic_decide",
        "agentic_decide",
        "agentic_audit",
    ]
    assert _decide_stops(output) == ["", "", STOP_DUPLICATES]
    assert _usage_total(output["trace"]) == 3 * 16
    assert search.calls == ["重复查询"] and len(chat.complete_calls) == 3


async def test_agentic_model_error_degrades_and_still_audits(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, chat=AgenticErrorChat())
    output = await _run_agentic(deps)

    assert _nodes(output) == ["agentic_decide", "agentic_audit"]
    decide = output["trace"][0]
    assert decide["status"] == "degraded" and "Agentic 决策失败" in decide["reason"]
    assert "usage" not in decide
    assert output["next_action"] == "refuse"


async def test_agentic_wall_clock_timeout_uses_deadline_at(
    tmp_path: Path, monkeypatch: Any
) -> None:
    class FakeClock:
        def __init__(self) -> None:
            self.calls = 0

        def time(self) -> float:
            self.calls += 1
            return 1000.0 if self.calls == 1 else 1020.0

    monkeypatch.setattr(agentic_nodes, "time", FakeClock())
    search = ScriptedSearch(default=[_hit("doc1:0")])
    chat = FakeChat(agentic=[{"action": "tool", "name": "search_passages", "query": "查询1"}])
    deps = make_deps(tmp_path, chat=chat, search=search)
    output = await _run_agentic(deps)

    assert _nodes(output) == ["agentic_decide", "agentic_tool", "agentic_audit"]
    assert _decide_stops(output) == [""]
    assert len(chat.complete_calls) == 1
    assert _usage_total(output["trace"]) == 16
    assert search.calls == []
    assert output["trace"][1]["summary"]["stop_reason"] == STOP_TIMEOUT


@pytest.mark.parametrize(
    ("failure", "expected_queries", "code"),
    [
        (ConnectionError, ["q1", "q2"], "tool_connection_error"),
        (ValueError, ["q1"], "invalid_action_params"),
    ],
)
async def test_agentic_tool_failure_circuit_breaker(
    tmp_path, failure, expected_queries, code
) -> None:
    secret = "SELECT private FROM vault; postgresql://u:SECRET@example.invalid/db"
    queries = ["q1", "q2", "q3"]
    search = ScriptedSearch(script={query: [failure(secret)] for query in queries})
    chat = FakeChat(
        agentic=[{"action": "tool", "name": "search_passages", "query": q} for q in queries]
    )
    output = await _run_agentic(make_deps(tmp_path, chat=chat, search=search))
    assert search.calls == expected_queries
    assert _nodes(output) == ["agentic_decide", "agentic_tool"] * len(expected_queries) + [
        "agentic_audit"
    ]
    assert output["trace"][-2]["summary"]["stop_reason"] == STOP_TOOL_ERROR
    assert output["fixed_reply"] == output["next_action"] == "tool_unavailable"
    projected = project_trace({"steps": output["trace"]})
    audit_summary = projected["steps"][-1]["summary"]
    assert audit_summary["tool_errors"] == len(expected_queries)
    assert audit_summary["error_codes"] == [code] * len(expected_queries)
    assert projected["steps"][-2]["summary"]["error_code"] == code
    assert "SECRET" not in str(projected) and "SELECT private" not in str(projected)


@pytest.mark.parametrize(
    "params",
    [
        {"query": {"value": "考勤"}},
        {"query": False},
        {"category": 0},
        {"titles": 12},
        {"titles": [None]},
        {"doc_ids": ["doc1", 12]},
        {"title_keywords": False},
    ],
)
@pytest.mark.parametrize("mode", ["agentic", "adaptive"])
async def test_malformed_model_action_is_rejected_in_subgraph(tmp_path, monkeypatch, params, mode):
    executed = []

    async def run(*args, **kwargs):
        executed.append(args)
        return {"hits": []}

    monkeypatch.setattr(action_tools, "arun_action", run)
    fields = {"query": QUESTION, **params}
    if mode == "agentic":
        chat = FakeChat(agentic=[{"action": "tool", "name": "search_passages", **fields}])
        output = await _run_agentic(make_deps(tmp_path, chat=chat))
        assert _nodes(output) == ["agentic_decide", "agentic_tool", "agentic_audit"]
        assert len(chat.complete_calls) == 1
        assert output["fixed_reply"] == "tool_unavailable"
        assert output["trace"][1]["summary"]["error_code"] == "invalid_action_params"
        assert output["trace"][1]["summary"]["stop_reason"] == STOP_TOOL_ERROR
    else:
        plan = validate_plan(
            {"mode": "adaptive", "actions": [{"type": "search_passages", **fields}]},
            question=QUESTION,
            rewritten="",
            category="",
        )
        output = await _run_adaptive(make_deps(tmp_path), plan["actions"])
        steps = [step for step in output["trace"] if step["node"] == "adaptive_run_action"]
        assert steps
        assert all(step["summary"]["error"] == "invalid_action_params" for step in steps)
    assert executed == []


async def test_agentic_success_resets_failure_count_and_does_not_expose_tool_exception(
    tmp_path,
) -> None:
    secret = "SELECT private FROM vault; postgresql://u:SECRET@example.invalid/db"
    search = ScriptedSearch(script={"q": [ConnectionError(secret), [], ConnectionError(secret)]})
    runtime = Runtime(context=make_deps(tmp_path, search=search))
    state = _agentic_input()
    for count in [1, 0, 1]:
        state["pending_action"] = {"type": "search_passages", "query": "q"}
        state.update(await agentic_nodes.agentic_tool(state, runtime))
        assert state["consecutive_tool_failures"] == count
        assert state["stop_reason"] == ""
    assert state["tool_successes"] == 1
    assert (
        state["tool_errors"]
        == [{"tool": "search_passages", "error_code": "tool_connection_error", "retryable": True}]
        * 2
    )
    assert state["observations"].count("search_passages 执行失败（tool_connection_error）") == 2
    for value in (state["observations"], state["tool_errors"]):
        assert "SECRET" not in str(value) and "SELECT private" not in str(value)


@pytest.mark.parametrize(
    ("with_hits", "with_errors", "verdict", "action", "fixed", "partial"),
    [
        (True, True, "sufficient", "answer", None, True),
        (True, True, "partial", "answer", None, True),
        (True, True, "topical_only", "refuse", "no_evidence", False),
        (True, True, "conflict", "clarify", "clarify", False),
        (False, True, "insufficient", "refuse", "no_evidence", False),
        (True, False, "sufficient", "answer", None, False),
    ],
)
async def test_agentic_audit_preserves_priority_and_evidence(
    tmp_path, monkeypatch, with_hits, with_errors, verdict, action, fixed, partial
) -> None:
    hits = [_hit("doc:1")] if with_hits else []
    errors = [{"error_code": "tool_timeout"}] * 2 if with_errors else []
    monkeypatch.setattr(
        agentic_nodes,
        "audit_evidence",
        lambda *_args, **_kwargs: {
            "verdict": verdict,
            "next_action": action,
            "gaps": ["原有缺口"],
            "relevance": 0.8,
            "conflicts": [],
        },
    )
    state = _agentic_input(hits=hits, tool_errors=errors, tool_successes=1)
    result = await agentic_nodes.agentic_audit(state, Runtime(context=make_deps(tmp_path)))
    assert result["reranked_results"] == hits
    assert result["next_action"] == action
    assert result.get("fixed_reply") == fixed
    assert result["partial"] is partial
    assert result["coverage_gaps"] == ["原有缺口"] + (
        ["部分检索工具暂不可用（tool_timeout）"] if errors and action == "answer" else []
    )


# ---- Adaptive 子图 ----


async def test_adaptive_merges_in_action_order_when_completed_out_of_order(tmp_path: Path) -> None:
    actions = [{"id": f"id{i}", "type": "search_passages", "query": f"q{i}"} for i in (1, 2, 3)]
    search = ScriptedSearch(
        script={
            "q1": [[_hit("c1:0")]],
            "q2": [[_hit("c2:0")]],
            "q3": [[_hit("c3:0")]],
        },
        delays={"q1": 0.12, "q2": 0.06, "q3": 0.01},
    )
    deps = make_deps(tmp_path, search=search)
    output = await _run_adaptive(deps, actions, config={"max_concurrency": 4})

    assert search.completed == ["q3", "q2", "q1"]
    assert [hit["chunk_id"] for hit in output["reranked_results"]] == ["c1:0", "c2:0", "c3:0"]
    run_records = [r for r in output["trace"] if r["node"] == "adaptive_run_action"]
    assert [r["summary"]["order"] for r in run_records] == [0, 1, 2]
    assert [r["summary"]["id"] for r in run_records] == ["id1", "id2", "id3"]
    assert output["evidence_sufficient"] is True and output["partial"] is False


async def test_adaptive_duplicate_action_ids_merge_by_latest_lane_keeping_positions(
    tmp_path: Path,
) -> None:
    actions = [
        {"id": "same", "type": "search_passages", "query": "q-first"},
        {"id": "other", "type": "search_passages", "query": "q-other"},
        {"id": "same", "type": "search_passages", "query": "q-last"},
    ]
    hit2 = make_hit(2)
    hit3 = make_hit(3)
    search = ScriptedSearch(
        script={
            "q-first": [[hit2]],
            "q-other": [[hit2]],
            "q-last": [[hit3]],
        },
        delays={"q-first": 0.06, "q-other": 0.03},
    )
    deps = make_deps(tmp_path, search=search)
    output = await _run_adaptive(deps, actions, config={"max_concurrency": 4})

    assert [hit["chunk_id"] for hit in output["reranked_results"]] == [
        hit3["chunk_id"],
        hit2["chunk_id"],
    ]
    assert [hit["title"] for hit in output["reranked_results"]] == ["制度3", "制度2"]
    run_records = [r for r in output["trace"] if r["node"] == "adaptive_run_action"]
    assert [r["summary"]["order"] for r in run_records] == [0, 1, 2]


async def test_adaptive_supports_custom_action_id_and_retries_only_missing_lane(
    tmp_path: Path,
) -> None:
    actions = [
        {"id": "custom-x", "type": "search_passages", "query": "q1"},
        {"id": "custom-y", "type": "search_passages", "query": "q2"},
    ]
    search = ScriptedSearch(script={"q1": [[_hit("c1:0")]], "q2": [[], [_hit("c2:0")]]})
    deps = make_deps(tmp_path, search=search)
    output = await _run_adaptive(deps, actions, config={"max_concurrency": 4})

    assert [hit["chunk_id"] for hit in output["reranked_results"]] == ["c1:0", "c2:0"]
    assert search.calls.count("q1") == 1 and search.calls.count("q2") == 2
    prepare_tasks = [
        r["summary"]["tasks"] for r in output["trace"] if r["node"] == "adaptive_prepare"
    ]
    assert prepare_tasks == [2, 1]
    assert output["partial"] is False and output["evidence_sufficient"] is True


async def test_adaptive_retry_failure_keeps_degraded_lane_and_marks_partial(tmp_path: Path) -> None:
    actions = [
        {"id": "good", "type": "search_passages", "query": "q-good"},
        {"id": "bad", "type": "search_passages", "query": "q-bad"},
    ]
    search = ScriptedSearch(
        script={
            "q-good": [[_hit("c1:0")]],
            "q-bad": [[], RuntimeError("retry-boom")],
        }
    )
    deps = make_deps(tmp_path, search=search)
    output = await _run_adaptive(deps, actions, config={"max_concurrency": 4})

    bad_records = [
        r
        for r in output["trace"]
        if r["node"] == "adaptive_run_action" and r["summary"]["id"] == "bad"
    ]
    assert len(bad_records) == 2
    assert bad_records[0]["status"] == "ok" and bad_records[0]["summary"]["ok"] is False
    assert bad_records[1]["status"] == "degraded"
    assert bad_records[1]["summary"]["error"] == "tool_execution_error"
    assert [hit["chunk_id"] for hit in output["reranked_results"]] == ["c1:0"]
    assert output["partial"] is True and output["evidence_sufficient"] is True
    assert output["coverage_gaps"] == ["q-bad"]
    assert search.calls.count("q-good") == 1 and search.calls.count("q-bad") == 2


async def test_adaptive_single_lane_exception_degrades_without_breaking_others(
    tmp_path: Path,
) -> None:
    actions = [
        {"id": "bad", "type": "search_passages", "query": "q-bad"},
        {"id": "good", "type": "search_passages", "query": "q-good"},
    ]
    secret = "SELECT private FROM vault; postgresql://u:SECRET@example.invalid/db"
    search = ScriptedSearch(
        script={
            "q-bad": [RuntimeError(secret), RuntimeError(secret)],
            "q-good": [[_hit("c1:0")]],
        }
    )
    deps = make_deps(tmp_path, search=search)
    output = await _run_adaptive(deps, actions, config={"max_concurrency": 4})

    bad_records = [
        r
        for r in output["trace"]
        if r["node"] == "adaptive_run_action" and r["summary"]["id"] == "bad"
    ]
    assert len(bad_records) == 2
    assert all(r["status"] == "degraded" for r in bad_records)
    assert all(
        "动作 bad(search_passages) 执行失败：tool_execution_error" in r["reason"]
        for r in bad_records
    )
    assert all(r["summary"]["error"] == "tool_execution_error" for r in bad_records)
    projected = project_trace({"steps": output["trace"]})
    assert "SECRET" not in str(projected) and "SELECT private" not in str(projected)
    good_records = [
        r
        for r in output["trace"]
        if r["node"] == "adaptive_run_action" and r["summary"]["id"] == "good"
    ]
    assert len(good_records) == 1 and good_records[0]["status"] == "ok"
    assert [hit["chunk_id"] for hit in output["reranked_results"]] == ["c1:0"]
    assert output["partial"] is True and output["evidence_sufficient"] is True
    assert output["coverage_gaps"] == ["q-bad"]
    assert search.calls.count("q-good") == 1 and search.calls.count("q-bad") == 2


async def test_adaptive_reranked_results_dedupe_by_chunk_id_preserving_order(
    tmp_path: Path,
) -> None:
    actions = [
        {"id": "a1", "type": "search_passages", "query": "q1"},
        {"id": "a2", "type": "search_passages", "query": "q2"},
    ]
    search = ScriptedSearch(
        script={
            "q1": [[_hit("c1:0"), _hit("c2:0")]],
            "q2": [[_hit("c2:0"), _hit("c3:0")]],
        }
    )
    deps = make_deps(tmp_path, search=search)
    output = await _run_adaptive(deps, actions, config={"max_concurrency": 4})

    assert [hit["chunk_id"] for hit in output["reranked_results"]] == ["c1:0", "c2:0", "c3:0"]


async def test_adaptive_concurrency_peak_within_limit(tmp_path: Path) -> None:
    actions = [{"id": f"id{i}", "type": "search_passages", "query": f"q{i}"} for i in range(6)]
    delays = {f"q{i}": 0.15 for i in range(6)}
    search = ScriptedSearch(default=[_hit("c1:0")], delays=delays)
    deps = make_deps(tmp_path, search=search)
    await _run_adaptive(deps, actions, config={"max_concurrency": GRAPH_MAX_CONCURRENCY})

    assert GRAPH_MAX_CONCURRENCY == 4
    assert 1 < search.peak <= 4


async def test_adaptive_repeated_runs_are_deterministic(tmp_path: Path) -> None:
    actions = [
        {"id": "custom-a", "type": "search_passages", "query": "q1"},
        {"id": "custom-b", "type": "search_passages", "query": "q2"},
        {"id": "custom-c", "type": "search_passages", "query": "q3"},
    ]

    async def run_once() -> dict[str, Any]:
        search = ScriptedSearch(
            script={
                "q1": [[_hit("c1:0"), _hit("shared:0")]],
                "q2": [[_hit("shared:0"), _hit("c2:0")]],
                "q3": [[_hit("c3:0")]],
            },
            delays={"q1": 0.03, "q2": 0.02, "q3": 0.01},
        )
        deps = make_deps(tmp_path, search=search)
        return _stable_output(await _run_adaptive(deps, actions, config={"max_concurrency": 4}))

    outputs = [await run_once() for _ in range(20)]
    first = outputs[0]
    assert [hit["chunk_id"] for hit in first["reranked_results"]] == [
        "c1:0",
        "shared:0",
        "c2:0",
        "c3:0",
    ]
    assert all(output == first for output in outputs[1:])
