"""Agent 节点与条件边独立单测：DI、@traced、状态清理与各节点边界行为。"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Overwrite
from tests.support.fake_agent import (
    FakeChat,
    FakeReranker,
    FakeTraces,
    make_deps,
    make_hit,
    unavailable,
)

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.graphs.adaptive import (
    after_adaptive_evaluate,
    build_adaptive_graph,
    dispatch_adaptive_actions,
)
from rag_agent.agent.graphs.agentic import after_agentic_decide, build_agentic_graph
from rag_agent.agent.graphs.rag_qa import build_rag_graph
from rag_agent.agent.nodes import adaptive as adaptive_nodes
from rag_agent.agent.nodes import bypass as bypass_nodes
from rag_agent.agent.nodes.adaptive import (
    adaptive_evaluate,
    adaptive_merge,
    adaptive_prepare,
    adaptive_run_action,
)
from rag_agent.agent.nodes.agentic import (
    STOP_FINISH,
    STOP_TIMEOUT,
    agentic_audit,
    agentic_decide,
    agentic_tool,
)
from rag_agent.agent.nodes.answer import (
    assemble_context,
    generate_answer,
    quality_gate,
    validate_answer,
)
from rag_agent.agent.nodes.bypass import chitchat_fallback, reply_chitchat, reply_fixed
from rag_agent.agent.nodes.finish import format_response, persist_trace
from rag_agent.agent.nodes.initialize import initialize
from rag_agent.agent.nodes.plan import plan_request, prepare_standard
from rag_agent.agent.nodes.retrieve import (
    dense_retrieval,
    evaluate_retrieval,
    fusion,
    rerank,
    sparse_retrieval,
)
from rag_agent.agent.nodes.route import fast_route
from rag_agent.agent.planning.prompts import AGENTIC_SYSTEM, PLAN_SYSTEM
from rag_agent.agent.planning.types import CHITCHAT_FALLBACK, MAX_CHITCHAT_TRIES
from rag_agent.agent.planning.validate import validate_plan
from rag_agent.agent.routers import (
    after_adaptive,
    after_agentic,
    after_chitchat,
    after_gate,
    after_plan,
    after_route,
    after_standard,
)
from rag_agent.agent.state import RESET_KEY, AgentState
from rag_agent.agent.tracing import NODE_ATTR, traced

QUESTION = "迟到怎么处理？"
REMOVED_STATE_KEYS = {"lanes", "retry_lane_ids", "adaptive_retry", "react_steps"}


def _rt(deps: AgentDeps) -> Runtime[AgentDeps]:
    return Runtime(context=deps)


def _state(**overrides: Any) -> dict[str, Any]:
    state: dict[str, Any] = {
        "question": QUESTION,
        "request_id": "r1",
        "user_id": "u1",
        "session_id": "s1",
        "category": "",
        "messages": [],
    }
    state.update(overrides)
    return state


class RaisingChat(FakeChat):
    """在指定系统提示词上抛模型错误，用于覆盖降级分支。"""

    def __init__(self, system: str, error: Exception) -> None:
        super().__init__()
        self._raise_on = system
        self._raise_error = error

    def complete(self, messages, **kwargs):  # type: ignore[override]
        if messages and messages[0].content == self._raise_on:
            raise self._raise_error
        return super().complete(messages, **kwargs)


# ---- @traced 与依赖注入 ----


def test_traced_keeps_one_arg_signature_and_records_trace() -> None:
    @traced("one", lambda u: {"value": u["value"]}, inputs=lambda s: {"q": s["q"]})
    def node(state: dict[str, Any]) -> dict[str, Any]:
        return {"value": state["q"] + "!"}

    assert list(inspect.signature(node).parameters) == ["state"]
    update = node({"q": "hi"})
    assert update["value"] == "hi!"
    record = update["trace"][-1]
    assert record["node"] == "one" and record["status"] == "ok"
    assert record["input"] == {"q": "hi"} and record["summary"] == {"value": "hi!"}


def test_traced_supports_two_arg_runtime_and_inputs() -> None:
    deps = make_deps(Path("."))
    runtime = _rt(deps)

    @traced("two", inputs=lambda s, r: {"x": r.context.settings.kb_name})
    def node(state: dict[str, Any], runtime: Runtime[AgentDeps]) -> dict[str, Any]:
        return {"seen": runtime.context.settings.kb_name}

    assert list(inspect.signature(node).parameters) == ["state", "runtime"]
    update = node({"q": "hi"}, runtime)
    assert update["seen"] == deps.settings.kb_name
    assert update["trace"][-1]["input"] == {"x": deps.settings.kb_name}


def test_traced_supports_reset_and_degraded_and_usage() -> None:
    @traced("pure", reset=True)
    def node(state: dict[str, Any]) -> dict[str, Any]:
        return {"value": 1, "_degraded": "bad", "_usage": {"total_tokens": 3}}

    update = node({})
    trace = update["trace"]
    assert trace[0] == {RESET_KEY: True}
    record = trace[-1]
    assert record["status"] == "degraded" and record["reason"] == "bad"
    assert record["usage"] == {"total_tokens": 3}
    assert "_degraded" not in update and "_usage" not in update


@pytest.mark.parametrize("takes_runtime", [False, True])
def test_traced_marks_node_attr_on_exception(takes_runtime: bool) -> None:
    if takes_runtime:

        @traced("boom_two")
        def node(state: dict[str, Any], runtime: Any) -> dict[str, Any]:
            raise RuntimeError("x")

        with pytest.raises(RuntimeError) as caught:
            node({}, _rt(make_deps(Path("."))))
    else:

        @traced("boom_one")
        def node(state: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("x")

        with pytest.raises(RuntimeError) as caught:
            node({})
    assert getattr(caught.value, NODE_ATTR) == ("boom_two" if takes_runtime else "boom_one")


def _boom_inputs_one(state: Any) -> dict[str, Any]:
    raise ValueError("inputs-one")


def _boom_inputs_two(state: Any, runtime: Any) -> dict[str, Any]:
    raise ValueError("inputs-two")


def _boom_summarize(update: dict[str, Any]) -> dict[str, Any]:
    raise ValueError("summary")


@pytest.mark.parametrize(
    ("name", "inputs", "summarize"),
    [
        ("cb-inputs-one", _boom_inputs_one, None),
        ("cb-inputs-two", _boom_inputs_two, None),
        ("cb-summarize", None, _boom_summarize),
    ],
)
def test_traced_marks_node_attr_when_callbacks_raise(
    name: str,
    inputs: Any,
    summarize: Any,
) -> None:
    @traced(name, summarize, inputs=inputs)
    def node(state: dict[str, Any], runtime: Any) -> dict[str, Any]:
        return {"value": 1}

    with pytest.raises(ValueError) as caught:
        node({}, _rt(make_deps(Path("."))))
    assert getattr(caught.value, NODE_ATTR) == name


def test_graphs_use_agent_deps_context_schema_and_subgraph_checkpointer_off() -> None:
    parent = build_rag_graph(InMemorySaver())
    agentic = build_agentic_graph()
    adaptive = build_adaptive_graph()
    assert parent.context_schema is AgentDeps
    assert agentic.context_schema is AgentDeps
    assert adaptive.context_schema is AgentDeps
    assert agentic.checkpointer is False
    assert adaptive.checkpointer is False


# ---- 状态清理（AC-7） ----


async def test_removed_private_keys_are_gone_from_state_and_initialize() -> None:
    annotations = set(AgentState.__annotations__)
    assert not (REMOVED_STATE_KEYS & annotations)
    assert "chitchat_attempt" in annotations

    update = await initialize(
        _state(
            question="  迟到怎么处理？ ",
            category=" 人事 ",
            intent="knowledge_qa",
            answer="旧答案",
            lanes=[{"id": "old"}],
        )
    )
    assert not (REMOVED_STATE_KEYS & set(update))
    assert update["chitchat_attempt"] == 0
    assert update["intent"] == "" and update["answer"] == ""
    assert update["question"] == "迟到怎么处理？" and update["category"] == "人事"
    assert update["trace"][0] == {RESET_KEY: True}
    assert len(update["messages"]) == 1 and update["messages"][0].content == "迟到怎么处理？"


# ---- 主图节点 ----


async def test_fast_route_shortcut_and_model_usage(tmp_path: Path) -> None:
    chat = FakeChat()
    deps = make_deps(tmp_path, chat=chat)
    runtime = _rt(deps)

    shortcut = await fast_route({"question": "你好", "messages": []}, runtime)
    assert shortcut["intent"] == "chitchat" and shortcut["need_retrieval"] is False
    assert "usage" not in shortcut["trace"][-1]
    assert chat.complete_calls == []

    routed = await fast_route({"question": "迟到怎么处理？", "messages": []}, runtime)
    assert routed["intent"] == "knowledge_qa" and routed["need_retrieval"] is True
    assert routed["trace"][-1]["usage"]["total_tokens"] == 16


async def test_fast_route_degrades_on_model_error(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, chat=FakeChat(classify_error=unavailable()))
    update = await fast_route({"question": "迟到怎么处理？", "messages": []}, _rt(deps))
    assert update["intent"] == "knowledge_qa"
    assert update["trace"][-1]["status"] == "degraded"


async def test_prepare_standard_uses_rewritten_query_and_retry_uses_question(
    tmp_path: Path,
) -> None:
    deps = make_deps(tmp_path)
    runtime = _rt(deps)
    first = await prepare_standard(
        _state(rewritten_query="迟到的规定", retrieval_retry=0, need={"task": "lookup"}), runtime
    )
    assert first["mode"] == "standard"
    assert first["retrieval_config"]["query"] == "迟到的规定"
    retry = await prepare_standard(
        _state(rewritten_query="迟到的规定", retrieval_retry=1, need={"task": "lookup"}), runtime
    )
    assert retry["retrieval_config"]["query"] == QUESTION
    assert retry["retrieval_config"]["retry"] == 1


async def test_plan_request_returns_plan_and_usage(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, chat=FakeChat(rewrite="迟到的处理规定"))
    update = await plan_request(_state(messages=[]), _rt(deps))
    assert update["mode"] == "standard"
    assert update["rewritten_query"] == "迟到的处理规定"
    assert update["actions"]
    assert update["trace"][-1]["usage"]["total_tokens"] == 16


async def test_plan_request_degrades_when_plan_model_fails(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, chat=RaisingChat(PLAN_SYSTEM, unavailable()))
    update = await plan_request(_state(messages=[]), _rt(deps))
    assert update["mode"] == "standard"
    assert update["trace"][-1]["status"] == "degraded"


async def test_retrieval_chain_nodes(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, reranker=FakeReranker(order=[1, 0]), agent_rerank=True)
    runtime = _rt(deps)
    config = {
        "query": "迟到怎么处理？",
        "candidate_k": 10,
        "fusion_k": 20,
        "top_k": 5,
        "rerank": True,
    }
    dense = await dense_retrieval(_state(retrieval_config=config, filters={}), runtime)
    sparse = await sparse_retrieval(_state(retrieval_config=config, filters={}), runtime)
    assert dense["vector_results"] and sparse["keyword_results"]
    assert dense["trace"][-1]["input"]["candidate_k"] == 10

    fused = await fusion(
        _state(
            retrieval_config=config,
            vector_results=dense["vector_results"],
            keyword_results=sparse["keyword_results"],
        )
    )
    assert fused["fused_results"]
    ranked = await rerank(
        _state(retrieval_config=config, fused_results=fused["fused_results"]), runtime
    )
    assert ranked["reranked_results"][0]["rerank_score"] is not None

    evaluated = await evaluate_retrieval(
        _state(
            retrieval_config=config,
            question=QUESTION,
            need={},
            reranked_results=ranked["reranked_results"],
            retrieval_retry=0,
        ),
        runtime,
    )
    assert evaluated["evidence_audit"]["verdict"] == "sufficient"
    assert evaluated["trace"][-1]["input"]["threshold"] == deps.settings.agent_evidence_threshold


async def test_rerank_degrades_when_reranker_fails(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, reranker=FakeReranker(error=unavailable()), agent_rerank=True)
    config = {"query": QUESTION, "top_k": 5, "rerank": True}
    update = await rerank(
        _state(retrieval_config=config, fused_results=[make_hit(1)]),
        _rt(deps),
    )
    assert update["trace"][-1]["status"] == "degraded"
    assert update["reranked_results"] == [make_hit(1)][:5]


async def test_assemble_generate_validate_and_quality_gate(tmp_path: Path) -> None:
    chat = FakeChat(answers=["迟到超过30分钟按旷工半天处理 [1]。"])
    deps = make_deps(tmp_path, chat=chat)
    runtime = _rt(deps)
    state = _state(
        need_retrieval=True,
        evidence_sufficient=True,
        reranked_results=[make_hit(1)],
        citations=[],
        context="",
        retry_count=0,
        validation_result={},
    )
    assembled = await assemble_context(state)
    state.update(assembled)
    assert state["citations"] and state["context"]
    generated = await generate_answer(state, runtime)
    state.update(generated)
    assert state["answer"] == "迟到超过30分钟按旷工半天处理 [1]。"
    assert generated["trace"][-1]["usage"]["total_tokens"] == 28
    validated = await validate_answer(state, runtime)
    assert validated["validation_result"]["passed"] is True
    state.update(validated)
    gate = await quality_gate(state)
    assert gate["next_action"] == "finish"

    failed = await quality_gate(
        {
            "validation_result": {"passed": False, "issues": ["missing_citation"]},
            "retry_count": 0,
            "citations": [],
            "context": "",
        }
    )
    assert failed["next_action"] == "regenerate" and failed["retry_count"] == 1
    fallback = await quality_gate(
        {
            "validation_result": {"passed": False, "issues": ["missing_citation"]},
            "retry_count": 1,
            "citations": [],
            "context": "",
        }
    )
    assert (
        fallback["next_action"] == "fallback" and fallback["validation_result"]["fallback"] is True
    )


async def test_format_response_and_persist_trace(tmp_path: Path) -> None:
    traces = FakeTraces()
    deps = make_deps(tmp_path, traces=traces)
    state = _state(
        answer="答案 [1]。",
        citations=[{"index": 1, "text": "原文", "title": "制度1"}],
        validation_result={"passed": True, "issues": [], "warnings": [], "cited": [1]},
        trace=[{"node": "rerank", "status": "degraded"}],
        trace_id="t1",
        started_at=0.0,
    )
    formatted = await format_response(state)
    response = formatted["response"]
    assert response["citations"] == [{"index": 1, "text": "原文", "title": "制度1"}]
    assert response["degraded"] == ["rerank"]
    message = formatted["messages"][0]
    assert message.additional_kwargs["trace_id"] == "t1"
    assert message.additional_kwargs["citations"] == response["citations"]

    state.update(formatted)
    persisted = await persist_trace(state, _rt(deps))
    saved_steps = persisted["trace_record"]["steps"]
    assert saved_steps == [*state["trace"], *persisted["trace"]]
    assert saved_steps[-1]["node"] == "persist_trace"
    no_traces = await persist_trace(state, _rt(make_deps(tmp_path)))
    assert "trace_record" not in no_traces


# ---- 寒暄与固定回复（AC-5） ----


async def test_reply_chitchat_single_attempt_and_reset_before_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(bypass_nodes, "emit", events.append)
    chat = FakeChat(chitchat_answers=["", "你好，我是制度助手。"])
    deps = make_deps(tmp_path, chat=chat)
    runtime = _rt(deps)

    first = await reply_chitchat(_state(chitchat_attempt=0, messages=[]), runtime)
    assert first["answer"] == "" and first["chitchat_attempt"] == 1
    assert first["trace"][-1]["usage"]["total_tokens"] == 28
    assert events == [{"type": "token", "text": ""}, {"type": "token", "text": ""}]
    assert len(chat.stream_calls) == 1

    events.clear()
    second = await reply_chitchat(_state(chitchat_attempt=1, messages=[]), runtime)
    assert second["answer"] == "你好，我是制度助手。" and second["chitchat_attempt"] == 2
    assert second["trace"][-1]["usage"]["total_tokens"] == 28
    assert events[0] == {"type": "reset"}
    assert any(e.get("text") for e in events[1:])


async def test_chitchat_fallback_emits_fallback_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(bypass_nodes, "emit", events.append)
    update = await chitchat_fallback(_state(chitchat_attempt=MAX_CHITCHAT_TRIES))
    assert update["answer"] == CHITCHAT_FALLBACK
    assert update["citations"] == [] and update["evidence_sufficient"] is False
    assert events == [{"type": "reset"}, {"type": "token", "text": CHITCHAT_FALLBACK}]
    assert update["trace"][-1]["node"] == "chitchat_fallback"

    events.clear()
    await chitchat_fallback(_state(chitchat_attempt=0))
    assert events == [{"type": "token", "text": CHITCHAT_FALLBACK}]


async def test_reply_fixed_variants(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(bypass_nodes, "emit", events.append)
    out = await reply_fixed(_state(intent="out_of_scope", fixed_reply="out_of_scope"))
    assert out["answer"] and out["fixed_reply"] == "out_of_scope"
    clarify = await reply_fixed(_state(fixed_reply="clarify", evidence_audit={"missing": ["北京"]}))
    assert "北京" in clarify["answer"]
    no_evidence = await reply_fixed(_state(fixed_reply="no_evidence"))
    assert no_evidence["fixed_reply"] == "no_evidence"
    assert len(events) == 3


# ---- 条件边 ----


def test_main_graph_routers() -> None:
    assert after_route({"intent": "chitchat"}) == "reply_chitchat"
    assert after_route({"intent": "out_of_scope"}) == "reply_fixed"
    assert after_route({"intent": "knowledge_qa", "needs_plan": True}) == "plan_request"
    assert after_route({"intent": "knowledge_qa", "needs_plan": False}) == "prepare_standard"

    assert after_plan({"mode": "adaptive"}) == "execute_adaptive"
    assert after_plan({"mode": "agentic"}) == "execute_agentic"
    assert after_plan({"mode": "standard"}) == ["dense_retrieval", "sparse_retrieval"]

    assert after_standard({"next_action": "retry_retrieval"}) == "prepare_standard"
    assert after_standard({"next_action": "refuse"}) == "reply_fixed"
    assert after_standard({"next_action": "clarify"}) == "reply_fixed"
    assert after_standard({"next_action": "continue"}) == "assemble_context"

    assert after_adaptive({"next_action": "refuse"}) == "reply_fixed"
    assert after_adaptive({"next_action": "clarify"}) == "reply_fixed"
    assert after_adaptive({"next_action": "retry_missing"}) == "assemble_context"
    assert after_adaptive({"next_action": "continue"}) == "assemble_context"

    assert after_agentic({"next_action": "refuse"}) == "reply_fixed"
    assert after_agentic({"next_action": "clarify"}) == "reply_fixed"
    assert after_agentic({"next_action": "continue"}) == "assemble_context"

    assert after_gate({"next_action": "regenerate"}) == "generate_answer"
    assert after_gate({"next_action": "finish"}) == "format_response"


def test_after_chitchat_routes_by_answer_and_attempts() -> None:
    assert after_chitchat({"answer": "你好。"}) == "format_response"
    assert after_chitchat({"answer": "  ", "chitchat_attempt": 1}) == "reply_chitchat"
    assert (
        after_chitchat({"answer": "", "chitchat_attempt": MAX_CHITCHAT_TRIES})
        == "chitchat_fallback"
    )


# ---- Agentic 节点 ----


async def test_agentic_decide_finish_and_timeout(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, chat=FakeChat(agentic=[{"action": "finish"}]))
    runtime = _rt(deps)
    state = _state(messages=[])
    update = await agentic_decide(state, runtime)
    assert update["stop_reason"] == STOP_FINISH
    assert update["pending_action"] is None
    assert isinstance(update["deadline_at"], float)
    assert update["iteration"] == 1
    assert update["trace"][-1]["usage"]["total_tokens"] == 16

    expired = await agentic_decide({**state, "deadline_at": 0.5, "iteration": 1}, runtime)
    assert expired["stop_reason"] == STOP_TIMEOUT
    assert "usage" not in expired["trace"][-1]


async def test_agentic_tool_and_audit(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    runtime = _rt(deps)
    action = {
        "id": "t1",
        "type": "search_passages",
        "query": QUESTION,
        "titles": [],
        "category": "",
        "title_keywords": [],
        "doc_ids": [],
    }
    tool_update = await agentic_tool(
        {
            "pending_action": action,
            "hits": [],
            "seen_chunks": [],
            "observations": [],
            "category": "",
        },
        runtime,
    )
    assert tool_update["pending_action"] is None
    assert tool_update["hits"] and tool_update["observations"]
    assert tool_update["trace"][-1]["node"] == "agentic_tool"

    audit = await agentic_audit(
        {
            "question": QUESTION,
            "rewritten_query": "",
            "hits": tool_update["hits"],
            "tool_calls": 1,
            "need": {},
        },
        runtime,
    )
    assert audit["next_action"] == "continue"
    assert audit["evidence_sufficient"] is True
    assert audit["reranked_results"] == tool_update["hits"]


async def test_agentic_decide_degrades_on_model_error(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, chat=RaisingChat(AGENTIC_SYSTEM, unavailable()))
    update = await agentic_decide(_state(messages=[]), _rt(deps))
    assert update["trace"][-1]["status"] == "degraded"
    assert "Agentic 决策失败" in update["trace"][-1]["reason"]


def test_after_agentic_decide_routes() -> None:
    assert after_agentic_decide({"pending_action": {"id": "t1"}}) == "agentic_tool"
    assert (
        after_agentic_decide({"pending_action": None, "stop_reason": STOP_FINISH})
        == "agentic_audit"
    )
    assert after_agentic_decide({"pending_action": None, "stop_reason": ""}) == "agentic_decide"


# ---- 规划校验 ----


def test_validate_plan_accepts_duplicate_and_auto_colliding_action_ids() -> None:
    draft = {
        "mode": "adaptive",
        "rewritten_query": "迟到怎么处理？",
        "task": "lookup",
        "evidence_kind": "passages",
        "actions": [
            {"type": "search_passages", "query": "q1"},
            {"id": "a1", "type": "search_passages", "query": "q2"},
            {"id": "same", "type": "search_passages", "query": "q3"},
            {"id": "same", "type": "search_passages", "query": "q4"},
        ],
    }
    plan = validate_plan(draft, question=QUESTION, rewritten=QUESTION, category="")
    assert plan["mode"] == "adaptive"
    assert [action["id"] for action in plan["actions"]] == ["a1", "a1", "same", "same"]


# ---- Adaptive 节点 ----


async def test_adaptive_prepare_assigns_original_order_and_overwrites_round() -> None:
    actions = [
        {"id": "custom-a", "type": "search_passages", "query": "a"},
        {"id": "custom-b", "type": "search_passages", "query": "b"},
        {"id": "custom-c", "type": "search_passages", "query": "c"},
    ]
    update = await adaptive_prepare({"actions": actions, "retry_lane_ids": ["custom-c"]})
    assert update["pending_tasks"] == [{"order": 2, "action": actions[2]}]
    assert isinstance(update["round_lanes"], Overwrite)
    assert update["round_lanes"].value == []
    full = await adaptive_prepare({"actions": actions, "retry_lane_ids": []})
    assert [task["order"] for task in full["pending_tasks"]] == [0, 1, 2]


def test_dispatch_adaptive_actions_builds_sends() -> None:
    assert dispatch_adaptive_actions({"pending_tasks": []}) == "adaptive_merge"
    task = {"order": 1, "action": {"id": "x", "type": "search_passages", "query": "q"}}
    routed = dispatch_adaptive_actions({"pending_tasks": [task], "category": "人事"})
    assert isinstance(routed, list) and len(routed) == 1
    assert routed[0].node == "adaptive_run_action"
    assert routed[0].arg == {"task": task, "category": "人事"}
    assert after_adaptive_evaluate({"next_action": "retry_missing"}) == "adaptive_prepare"
    assert after_adaptive_evaluate({"next_action": "continue"}) == END


async def test_adaptive_run_action_degrades_with_fixed_lane_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deps = make_deps(tmp_path)
    runtime = _rt(deps)

    async def boom(deps, action, *, category, top_k):
        return {
            "ok": False,
            "hits": [],
            "documents": [],
            "error_code": "tool_execution_error",
            "retryable": True,
        }

    monkeypatch.setattr(adaptive_nodes, "aexecute_action", boom)
    action = {"id": "lane-1", "type": "search_passages", "query": "坏查询"}
    update = await adaptive_run_action(
        {"task": {"order": 0, "action": action}, "category": ""}, runtime
    )
    assert update["round_lanes"] == [
        {
            "order": 0,
            "id": "lane-1",
            "type": "search_passages",
            "query": "坏查询",
            "ok": False,
            "hits": [],
            "error": "tool_execution_error",
        }
    ]
    record = update["trace"][-1]
    assert record["node"] == "adaptive_run_action" and record["status"] == "degraded"
    assert record["reason"] == "动作 lane-1(search_passages) 执行失败：tool_execution_error"

    async def interrupt(deps, action, *, category, top_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(adaptive_nodes, "aexecute_action", interrupt)
    with pytest.raises(KeyboardInterrupt):
        await adaptive_run_action({"task": {"order": 0, "action": action}, "category": ""}, runtime)


async def test_adaptive_merge_overrides_by_id_orders_and_dedupes() -> None:
    actions = [
        {"id": "custom-b", "type": "search_passages", "query": "b"},
        {"id": "custom-a", "type": "search_passages", "query": "a"},
    ]
    hit_b = make_hit(2)
    hit_a = make_hit(1)
    merged = await adaptive_merge(
        {
            "actions": actions,
            "lanes": [
                {"order": 0, "id": "custom-b", "ok": True, "hits": [hit_b]},
                {"order": 1, "id": "custom-a", "ok": True, "hits": [hit_a]},
            ],
            "round_lanes": [
                {"order": 1, "id": "custom-a", "ok": True, "hits": [hit_a, hit_b]},
            ],
        }
    )
    assert [lane["id"] for lane in merged["lanes"]] == ["custom-b", "custom-a"]
    assert [hit["chunk_id"] for hit in merged["reranked_results"]] == [
        hit_b["chunk_id"],
        hit_a["chunk_id"],
    ]

    overridden = await adaptive_merge(
        {
            "actions": actions[:1],
            "lanes": [{"order": 0, "id": "custom-b", "ok": True, "hits": [hit_b]}],
            "round_lanes": [{"order": 0, "id": "custom-b", "ok": False, "hits": []}],
        }
    )
    assert overridden["lanes"][0]["ok"] is False
    assert overridden["reranked_results"] == []


async def test_adaptive_merge_preserves_positions_for_duplicate_action_ids() -> None:
    actions = [
        {"id": "same", "type": "search_passages", "query": "q-first"},
        {"id": "other", "type": "search_passages", "query": "q-other"},
        {"id": "same", "type": "search_passages", "query": "q-last"},
    ]
    hit2 = make_hit(2)
    hit3 = make_hit(3)
    merged = await adaptive_merge(
        {
            "actions": actions,
            "lanes": [],
            "round_lanes": [
                {"order": 0, "id": "same", "ok": True, "hits": [hit2]},
                {"order": 1, "id": "other", "ok": True, "hits": [hit2]},
                {"order": 2, "id": "same", "ok": True, "hits": [hit3]},
            ],
        }
    )
    assert [lane["id"] for lane in merged["lanes"]] == ["same", "other", "same"]
    assert [lane["order"] for lane in merged["lanes"]] == [0, 1, 2]
    assert [hit["chunk_id"] for hit in merged["reranked_results"]] == [
        hit3["chunk_id"],
        hit2["chunk_id"],
    ]

    overridden = await adaptive_merge(
        {
            "actions": actions,
            "lanes": [
                {"order": 0, "id": "same", "ok": True, "hits": [hit2]},
                {"order": 1, "id": "other", "ok": True, "hits": [hit2]},
            ],
            "round_lanes": [{"order": 0, "id": "same", "ok": False, "hits": []}],
        }
    )
    assert [lane["id"] for lane in overridden["lanes"]] == ["same", "other", "same"]
    assert [lane["order"] for lane in overridden["lanes"]] == [0, 1, 2]
    assert all(lane["ok"] is False for lane in (overridden["lanes"][0], overridden["lanes"][2]))
    assert [hit["chunk_id"] for hit in overridden["reranked_results"]] == [hit2["chunk_id"]]


async def test_adaptive_evaluate_retry_and_refuse(tmp_path: Path) -> None:
    deps = make_deps(tmp_path)
    runtime = _rt(deps)
    actions = [{"id": "a1", "type": "search_passages", "query": QUESTION}]
    retry = await adaptive_evaluate(
        {
            "question": QUESTION,
            "rewritten_query": "",
            "actions": actions,
            "lanes": [
                {
                    "order": 0,
                    "id": "a1",
                    "type": "search_passages",
                    "query": QUESTION,
                    "ok": False,
                    "hits": [],
                }
            ],
            "reranked_results": [],
            "need": {},
            "adaptive_retry": 0,
        },
        runtime,
    )
    assert retry["next_action"] == "retry_missing"
    assert retry["retry_lane_ids"] == ["a1"] and retry["adaptive_retry"] == 1

    refused = await adaptive_evaluate(
        {
            "question": QUESTION,
            "rewritten_query": "",
            "actions": actions,
            "lanes": [
                {
                    "order": 0,
                    "id": "a1",
                    "type": "search_passages",
                    "query": QUESTION,
                    "ok": False,
                    "hits": [],
                }
            ],
            "reranked_results": [],
            "need": {},
            "adaptive_retry": 1,
        },
        runtime,
    )
    assert refused["next_action"] == "refuse" and refused["fixed_reply"] == "no_evidence"
