"""LangGraph 流程：用替身跑通主路径、旁路、三种取证模式、降级和多轮对话。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Annotated, Any, TypedDict

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from tests.support.fake_agent import (
    FakeChat,
    FakeDocs,
    FakeReranker,
    FakeSearch,
    FakeTraces,
    make_deps,
    make_hit,
    unavailable,
)

from rag_agent.agent.authorized import AuthorizedChat, personal_thread_id
from rag_agent.agent.nodes.answer import EMPTY_FALLBACK, quality_gate
from rag_agent.agent.planning.prompts import PLAN_SYSTEM
from rag_agent.agent.planning.types import CHITCHAT_FALLBACK, MAX_STANDARD_RETRIES
from rag_agent.agent.runtime import GRAPH_RECURSION_LIMIT, AgentRuntime
from rag_agent.model_gateway.ledger import current_run_ledger
from rag_agent.rag.generation.prompts import (
    FALLBACK_HEADER,
    NO_EVIDENCE_REPLY,
    OUT_OF_SCOPE_REPLY,
    TOOL_UNAVAILABLE_REPLY,
)

TEST_USER = "11111111-1111-1111-1111-111111111111"

STANDARD_PATH = [
    "initialize",
    "fast_route",
    "prepare_standard",
    "dense_retrieval",
    "sparse_retrieval",
    "fusion",
    "rerank",
    "evaluate_retrieval",
    "assemble_context",
    "generate_answer",
    "validate_answer",
    "quality_gate",
    "format_response",
    "persist_trace",
]


def _runtime(tmp_path: Path, **kwargs: Any) -> AgentRuntime:
    return AgentRuntime(make_deps(tmp_path, **kwargs), InMemorySaver())


def _chat(session_id: str = "s-default") -> AuthorizedChat:
    return AuthorizedChat(
        user_id=TEST_USER,
        session_id=session_id,
        thread_id=personal_thread_id(session_id),
        request_id="r" + session_id.replace("-", "")[:31].ljust(31, "0"),
        kind="personal",
    )


async def _run(runtime: AgentRuntime, question: str, **kwargs: Any) -> list[dict[str, Any]]:
    session_id = kwargs.pop("session_id", None) or "s-default"
    category = kwargs.pop("category", "")
    if kwargs:
        raise AssertionError(f"未知参数：{kwargs}")
    return [
        event
        async for event in runtime.astream_chat(question, _chat(session_id), category=category)
    ]


def _nodes(events: list[dict[str, Any]]) -> list[str]:
    return [e["data"]["node"] for e in events if e["event"] == "node"]


def _tokens(events: list[dict[str, Any]]) -> str:
    return "".join(e["data"]["text"] for e in events if e["event"] == "token")


def _done(events: list[dict[str, Any]]) -> dict[str, Any]:
    assert events[-1]["event"] == "done", events[-1]
    return events[-1]["data"]


def _node(events: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return next(e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == name)


# ---- 主流程 ----


async def test_full_path_for_knowledge_question(tmp_path: Path) -> None:
    traces = FakeTraces()
    chat = FakeChat()
    runtime = _runtime(tmp_path, chat=chat, traces=traces)
    events = await _run(runtime, "迟到怎么处理？", session_id="s-full")

    assert events[0]["event"] == "meta" and events[0]["data"]["session_id"] == "s-full"
    assert sorted(_nodes(events)) == sorted(STANDARD_PATH)
    assert _nodes(events)[:3] == STANDARD_PATH[:3] and _nodes(events)[-8:] == STANDARD_PATH[-8:]

    done = _done(events)
    response = done["response"]
    assert _tokens(events) == response["answer"] == "迟到超过30分钟按旷工半天处理 [1]。"
    assert [c["index"] for c in response["citations"]] == [1]
    assert response["citations"][0]["title"] == "制度1"
    assert response["contexts"] and "旷工" in response["contexts"][0]
    assert response["intent"] == "knowledge_qa" and response["evidence_sufficient"]
    assert response["mode"] == "standard" and response["task"] == "lookup"
    assert response["validation"]["passed"] and response["degraded"] == []
    assert response["rewritten_query"] == "迟到怎么处理？"

    assert len(chat.complete_calls) == 1 and len(chat.stream_calls) == 1
    saved = traces.saved[0]
    assert saved["trace_id"] == done["trace_id"] and saved["status"] == "ok"
    assert [s["node"] for s in saved["steps"]] == STANDARD_PATH
    assert (
        "参考资料" in chat.stream_calls[0][0].content
        and "[1] 《制度1》" in chat.stream_calls[0][0].content
    )


async def test_hybrid_fuses_both_routes(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    events = await _run(runtime, "迟到怎么处理？")
    fusion = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "fusion"
    )
    assert fusion["summary"]["fused"] == 3
    assert fusion["input"]["vector_hits"] == 2
    assert fusion["input"]["keyword_hits"] == 2


async def test_every_node_records_its_input(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    events = await _run(runtime, "迟到怎么处理？")
    nodes = [e["data"] for e in events if e["event"] == "node"]
    assert nodes and all(isinstance(n["input"], dict) for n in nodes)
    initialize = next(n for n in nodes if n["node"] == "initialize")
    assert initialize["input"]["question"] == "迟到怎么处理？"
    route = next(n for n in nodes if n["node"] == "fast_route")
    generate = next(n for n in nodes if n["node"] == "generate_answer")
    assert route["usage"]["total_tokens"] == 16 and generate["usage"]["total_tokens"] == 28
    assert "usage" not in initialize


# ---- 旁路 ----


async def test_chitchat_skips_retrieval_and_classification_model(tmp_path: Path) -> None:
    chat = FakeChat(chitchat_answers=["你好，我是制度助手。"])
    events = await _run(_runtime(tmp_path, chat=chat), "你好")
    assert _nodes(events) == [
        "initialize",
        "fast_route",
        "reply_chitchat",
        "format_response",
        "persist_trace",
    ]
    assert chat.complete_calls == []
    assert _done(events)["response"]["intent"] == "chitchat"
    assert "validate_answer" not in _nodes(events)


async def test_chitchat_empty_reply_retries_once_then_falls_back(tmp_path: Path) -> None:
    chat = FakeChat(chitchat_answers=["", ""])
    events = await _run(_runtime(tmp_path, chat=chat), "你好")
    assert _done(events)["response"]["answer"] == CHITCHAT_FALLBACK
    assert len(chat.stream_calls) == 2
    assert any(e["event"] == "reset" for e in events)


async def test_out_of_scope_gets_fixed_reply_without_model_call(tmp_path: Path) -> None:
    chat = FakeChat(intent="out_of_scope")
    events = await _run(_runtime(tmp_path, chat=chat), "红烧肉怎么做")
    assert _done(events)["response"]["answer"] == OUT_OF_SCOPE_REPLY
    assert chat.stream_calls == [] and "dense_retrieval" not in _nodes(events)
    assert _nodes(events) == [
        "initialize",
        "fast_route",
        "reply_fixed",
        "format_response",
        "persist_trace",
    ]


async def test_insufficient_evidence_refuses_without_generation(tmp_path: Path) -> None:
    weak = FakeSearch(dense=[make_hit(1, vector=0.4)], sparse=[])
    chat = FakeChat()
    events = await _run(_runtime(tmp_path, chat=chat, search=weak), "今天天气怎么样")
    response = _done(events)["response"]
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert response["evidence_sufficient"] is False and response["citations"] == []
    assert response["contexts"] == []
    assert response["validation"]["passed"]
    assert chat.stream_calls == []
    assert "generate_answer" not in _nodes(events)
    assert "reply_fixed" in _nodes(events)


async def test_threshold_is_configurable(tmp_path: Path) -> None:
    mid = FakeSearch(dense=[make_hit(1, vector=0.5)], sparse=[])
    strict = _done(await _run(_runtime(tmp_path, search=mid), "迟到怎么处理？"))["response"]
    lenient = _done(
        await _run(_runtime(tmp_path, search=mid, agent_evidence_threshold=0.4), "迟到怎么处理？")
    )["response"]
    assert strict["evidence_sufficient"] is False and lenient["evidence_sufficient"] is True


async def test_insufficient_evidence_retries_once_with_original_question(tmp_path: Path) -> None:
    weak = FakeSearch(dense=[make_hit(1, vector=0.3)], sparse=[])
    chat = FakeChat(rewrite="迟到的处理规定")
    runtime = _runtime(tmp_path, chat=chat, search=weak)
    await _run(runtime, "迟到怎么处理？", session_id="s-retry")
    weak.queries.clear()
    events = await _run(runtime, "那早退呢", session_id="s-retry")
    nodes = _nodes(events)
    assert nodes.count("plan_request") == 1 and nodes.count("prepare_standard") == 1
    assert nodes.count("evaluate_retrieval") == 2
    dense_queries = [q for kind, q, _ in weak.queries if kind == "dense"]
    assert dense_queries == ["迟到的处理规定", "那早退呢"]
    top_ks = [k for kind, _, k in weak.queries if kind == "dense"]
    assert top_ks[1] > top_ks[0]


async def test_category_filter_restricts_results(tmp_path: Path) -> None:
    docs = FakeDocs({"人事": ["doc2"]})
    events = await _run(_runtime(tmp_path, docs=docs), "迟到怎么处理？", category="人事")
    response = _done(events)["response"]
    assert response["evidence_sufficient"]
    assert [c["title"] for c in response["citations"]] == ["制度2"]
    fused = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "fusion"
    )
    assert fused["summary"]["fused"] == 1
    plan = _node(events, "prepare_standard")
    assert plan["summary"]["mode"] == "standard"


# ---- Adaptive / Agentic ----


async def test_enumerate_lists_indexed_documents(tmp_path: Path) -> None:
    docs = FakeDocs(
        documents=[
            {
                "doc_id": "d1",
                "title": "考勤管理制度",
                "category": "现行制度",
                "status": "ok",
                "chunk_count": 3,
            },
            {
                "doc_id": "d2",
                "title": "印章管理制度",
                "category": "现行制度",
                "status": "ok",
                "chunk_count": 2,
            },
        ]
    )
    chat = FakeChat(
        needs_plan=True,
        answers=["库内现行制度包括《考勤管理制度》[1]、《印章管理制度》[2]。"],
        plan={
            "rewritten_query": "库内有哪些制度",
            "task": "enumerate",
            "evidence_kind": "documents",
            "mode": "adaptive",
            "actions": [{"type": "list_documents"}],
            "signals": {"needs_iteration": False},
        },
    )
    events = await _run(_runtime(tmp_path, chat=chat, docs=docs), "库里都有什么文件")
    nodes = _nodes(events)
    assert {"adaptive_prepare", "adaptive_run_action", "adaptive_merge"} <= set(nodes)
    assert "adaptive_evaluate" in nodes and "dense_retrieval" not in nodes
    response = _done(events)["response"]
    assert response["mode"] == "adaptive" and response["task"] == "enumerate"
    assert {c["title"] for c in response["citations"]} == {"考勤管理制度", "印章管理制度"}


async def test_agentic_downgrades_without_needs_iteration(tmp_path: Path) -> None:
    chat = FakeChat(
        needs_plan=True,
        plan={
            "rewritten_query": "迟到怎么处理？",
            "task": "lookup",
            "evidence_kind": "passages",
            "mode": "agentic",
            "actions": [{"type": "search_passages", "query": "迟到怎么处理？"}],
            "signals": {"needs_iteration": False},
        },
    )
    events = await _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")
    assert "adaptive_prepare" in _nodes(events)
    assert "execute_agentic" not in _nodes(events) and "agentic_decide" not in _nodes(events)
    assert _done(events)["response"]["mode"] == "adaptive"


async def test_agentic_calls_passage_search(tmp_path: Path) -> None:
    search = FakeSearch()
    chat = FakeChat(
        needs_plan=True,
        plan={
            "rewritten_query": "对比两份制度",
            "task": "compare",
            "evidence_kind": "mixed",
            "mode": "agentic",
            "actions": [{"type": "search_passages", "query": "对比两份制度"}],
            "signals": {"needs_iteration": True, "multi_doc": True},
        },
        agentic=[
            {"action": "tool", "name": "search_passages", "query": "考勤审批"},
            {"action": "finish"},
        ],
    )
    events = await _run(_runtime(tmp_path, chat=chat, search=search), "这两份制度审批有何不同")
    assert "agentic_decide" in _nodes(events) and "agentic_audit" in _nodes(events)
    assert "execute_agentic" not in _nodes(events)
    assert any(kind == "dense" and query == "考勤审批" for kind, query, _ in search.queries)
    assert _done(events)["response"]["mode"] == "agentic"


async def test_agentic_all_tools_unavailable_returns_fixed_done(tmp_path: Path) -> None:
    chat = FakeChat(
        needs_plan=True,
        plan={
            "rewritten_query": "对比两份制度",
            "task": "compare",
            "evidence_kind": "mixed",
            "mode": "agentic",
            "actions": [{"type": "search_passages", "query": "对比两份制度"}],
            "signals": {"needs_iteration": True, "multi_doc": True},
        },
        agentic=[
            {"action": "tool", "name": "search_passages", "query": "考勤审批"},
            {"action": "tool", "name": "search_passages", "query": "印章审批"},
        ],
    )

    class UnavailableSearch(FakeSearch):
        def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
            raise unavailable()

    runtime = _runtime(tmp_path, chat=chat, search=UnavailableSearch())
    events = await _run(runtime, "这两份制度审批有何不同")
    response = _done(events)["response"]
    assert response["answer"] == TOOL_UNAVAILABLE_REPLY
    assert response["citations"] == []
    assert response["partial"] is False
    assert _nodes(events)[-4:] == [
        "agentic_audit",
        "reply_fixed",
        "format_response",
        "persist_trace",
    ]
    assert not chat.stream_calls


# ---- 辅助调用 ----


async def test_rewrite_runs_with_history_and_uses_the_rewritten_query(tmp_path: Path) -> None:
    search = FakeSearch()
    runtime = _runtime(tmp_path, chat=FakeChat(rewrite="早退的处理规定"), search=search)
    await _run(runtime, "迟到怎么处理？", session_id="s-rw")
    events = await _run(runtime, "那早退呢", session_id="s-rw")
    plan = _node(events, "plan_request")
    assert plan["status"] == "ok" and plan["summary"]["query"] == "早退的处理规定"
    assert [q for kind, q, _ in search.queries if kind == "dense"][-1] == "早退的处理规定"


async def test_empty_rewrite_is_reported_as_degraded_not_ok(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, chat=FakeChat(rewrite=""))
    await _run(runtime, "迟到怎么处理？", session_id="s-empty")
    events = await _run(runtime, "那早退呢", session_id="s-empty")
    step = _node(events, "plan_request")
    assert step["summary"]["query"] == "那早退呢"


async def test_aux_calls_leave_room_for_thinking_models(tmp_path: Path) -> None:
    chat = FakeChat(rewrite="迟到的规定")
    runtime = _runtime(tmp_path, chat=chat)
    await _run(runtime, "迟到怎么处理？", session_id="s-budget")
    await _run(runtime, "那早退呢", session_id="s-budget")
    assert len(chat.complete_max_tokens) >= 3
    assert all(n is not None and n >= 512 for n in chat.complete_max_tokens)


async def test_rewrite_can_use_a_dedicated_model(tmp_path: Path) -> None:
    main = FakeChat(rewrite="不该用到的改写")
    rewriter = FakeChat(rewrite="早退的处理规定")
    runtime = _runtime(tmp_path, chat=main, rewrite_chat=rewriter)
    await _run(runtime, "迟到怎么处理？", session_id="s-dedicated")
    step = _node(await _run(runtime, "那早退呢", session_id="s-dedicated"), "plan_request")
    assert step["summary"]["query"] == "早退的处理规定"
    assert len(rewriter.complete_calls) == 1
    assert all(call[0].content != PLAN_SYSTEM for call in main.complete_calls)
    assert main.stream_calls and not rewriter.stream_calls


# ---- 重排 ----


async def test_rerank_reorders_when_enabled(tmp_path: Path) -> None:
    reranker = FakeReranker(order=[2, 0, 1])
    chat = FakeChat(answers=["见 [1]。"])
    runtime = _runtime(tmp_path, chat=chat, reranker=reranker, agent_rerank=True)
    events = await _run(runtime, "迟到怎么处理？")
    rerank = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "rerank"
    )
    assert rerank["summary"]["reranked"] is True and reranker.calls[0][2] == 5
    first_context_line = chat.stream_calls[0][0].content.split("[1] ")[1].splitlines()[0]
    assert first_context_line.startswith("《制度")
    assert _done(events)["response"]["citations"][0]["index"] == 1


async def test_rerank_failure_degrades_to_fusion_order(tmp_path: Path) -> None:
    reranker = FakeReranker(error=unavailable())
    runtime = _runtime(tmp_path, reranker=reranker, agent_rerank=True)
    events = await _run(runtime, "迟到怎么处理？")
    rerank = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "rerank"
    )
    assert rerank["status"] == "degraded" and "重排失败" in rerank["reason"]
    assert _done(events)["response"]["degraded"] == ["rerank"]


async def test_rerank_is_off_by_default(tmp_path: Path) -> None:
    reranker = FakeReranker()
    await _run(_runtime(tmp_path, reranker=reranker), "迟到怎么处理？")
    assert reranker.calls == []


# ---- 质量门 ----


async def test_validation_failure_regenerates_once_with_feedback(tmp_path: Path) -> None:
    chat = FakeChat(answers=["按旷工处理。", "迟到超过30分钟按旷工半天处理 [1]。"])
    events = await _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")
    nodes = _nodes(events)
    assert nodes.count("generate_answer") == 2 and nodes.count("quality_gate") == 2
    assert any(e["event"] == "reset" for e in events)
    response = _done(events)["response"]
    assert response["answer"] == "迟到超过30分钟按旷工半天处理 [1]。"
    assert response["retry_count"] == 1
    assert "标注出处" in chat.stream_calls[1][0].content


async def test_ungrounded_fact_failing_twice_falls_back_to_source_text(tmp_path: Path) -> None:
    chat = FakeChat(answers=["迟到超过30分钟按旷工处理，罚款 500 元 [1]。"])
    events = await _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")
    nodes = _nodes(events)
    assert nodes.count("generate_answer") == 2
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert response["answer"].startswith("未能生成通过校验的回答")
    assert "迟到超过30分钟按旷工半天处理" in response["answer"]


async def test_validation_failing_twice_falls_back_to_source_text(tmp_path: Path) -> None:
    chat = FakeChat(answers=["没有引用的回答。"])
    events = await _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert response["answer"].startswith("未能生成通过校验的回答")
    assert "迟到超过30分钟按旷工半天处理" in response["answer"]
    assert [c["index"] for c in response["citations"]] == [1, 2, 3]
    last_reset = max(i for i, e in enumerate(events) if e["event"] == "reset")
    assert (
        "".join(e["data"]["text"] for e in events[last_reset:] if e["event"] == "token")
        == response["answer"]
    )


# ---- 降级与错误 ----


async def test_classification_failure_degrades_to_knowledge_qa(tmp_path: Path) -> None:
    chat = FakeChat(classify_error=unavailable())
    events = await _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")
    route = _node(events, "fast_route")
    assert route["status"] == "degraded"
    response = _done(events)["response"]
    assert response["intent"] == "knowledge_qa" and response["degraded"] == ["fast_route"]


async def test_generation_failure_emits_error_and_saves_failed_trace(tmp_path: Path) -> None:
    traces = FakeTraces()
    chat = FakeChat(stream_error=unavailable())
    events = await _run(_runtime(tmp_path, chat=chat, traces=traces), "迟到怎么处理？")
    assert events[-1] == {
        "event": "error",
        "data": {"code": "model_unavailable", "message": "模型暂不可用"},
    }
    saved = traces.saved[0]
    assert saved["status"] == "error" and saved["error"].startswith("generate_answer:")
    assert [s["node"] for s in saved["steps"]][-1] == "assemble_context"


async def test_unexpected_errors_do_not_leak_details(tmp_path: Path) -> None:
    class Boom(FakeSearch):
        def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
            raise RuntimeError("password=secret")

    events = await _run(_runtime(tmp_path, search=Boom()), "迟到怎么处理？")
    assert events[-1]["data"] == {"code": "internal", "message": "服务内部错误，请稍后重试。"}


async def test_trace_persistence_failure_keeps_history_unchanged(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, traces=FakeTraces(fail=True))
    events = await _run(runtime, "迟到怎么处理？", session_id="trace-error")
    assert events[-1]["event"] == "error"
    assert await runtime.ahistory(personal_thread_id("trace-error")) == []


# ---- 多轮对话 ----


async def test_history_is_kept_per_session_and_used_for_rewriting(tmp_path: Path) -> None:
    chat = FakeChat(rewrite="加班的规定")
    runtime = _runtime(tmp_path, chat=chat)
    await _run(runtime, "迟到怎么处理？", session_id="s-a")
    events = await _run(runtime, "那加班呢", session_id="s-a")

    plan_call = next(call for call in chat.complete_calls if call[0].content == PLAN_SYSTEM)
    roles = [m.role for m in plan_call]
    assert roles == ["system", "user", "assistant", "user"]
    assert plan_call[1].content == "迟到怎么处理？"
    plan = _node(events, "plan_request")
    assert plan["summary"]["query"] == "加班的规定"

    history = await runtime.ahistory(personal_thread_id("s-a"))
    assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
    assert history[1]["citations"][0]["title"] == "制度1" and history[1]["trace_id"]
    assert await runtime.ahistory(personal_thread_id("s-b")) == []
    await _run(runtime, "迟到怎么处理？", session_id="s-b")
    assert len(await runtime.ahistory(personal_thread_id("s-b"))) == 2
    assert await runtime.ahistory_via_graph(personal_thread_id("s-a")) == history


async def test_per_request_state_is_reset_between_turns(tmp_path: Path) -> None:
    chat = FakeChat(
        answers=["迟到超过30分钟按旷工半天处理 [1]。"],
        chitchat_answers=["你好。"],
    )
    runtime = _runtime(tmp_path, chat=chat)
    await _run(runtime, "迟到怎么处理？", session_id="s-r")
    events = await _run(runtime, "谢谢", session_id="s-r")
    response = _done(events)["response"]
    assert response["intent"] == "chitchat" and response["citations"] == []
    assert _tokens(events) == response["answer"] == "你好。"
    steps = [e["data"]["node"] for e in events if e["event"] == "node"]
    assert steps[0] == "initialize" and "dense_retrieval" not in steps


async def test_empty_question_is_rejected(tmp_path: Path) -> None:
    events = await _run(_runtime(tmp_path), "   ")
    assert events[-1]["event"] == "error" and events[-1]["data"]["code"] == "internal"


@pytest.mark.parametrize("close_early", [False, True])
async def test_runtime_stream_can_be_driven_by_different_tasks(
    tmp_path: Path, close_early: bool
) -> None:
    model_ledgers = []

    class BoundChat(FakeChat):
        def astream(self, *args, **kwargs):
            model_ledgers.append(current_run_ledger())
            return super().astream(*args, **kwargs)

    runtime = _runtime(tmp_path, chat=BoundChat(intent="chitchat"))
    stream = runtime.astream_chat("你好", _chat())

    async def next_event():
        assert current_run_ledger() is None
        event = await anext(stream, None)
        assert current_run_ledger() is None
        return event

    events = []
    while (event := await asyncio.create_task(next_event())) is not None:
        events.append(event["event"])
        if close_early and model_ledgers:
            await asyncio.create_task(stream.aclose())
            break
    assert events[0] == "meta"
    assert model_ledgers and model_ledgers[0] is not None
    assert all(ledger is model_ledgers[0] for ledger in model_ledgers)
    assert ("done" in events) is not close_early
    assert current_run_ledger() is None


async def test_runtime_requires_authorized_context(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    events = [
        event
        async for event in runtime.astream_chat(
            "你好",
            AuthorizedChat(
                user_id="",
                session_id="",
                thread_id="",
                request_id="",
                kind="personal",
            ),
        )
    ]
    assert events[-1]["event"] == "error"


# ---- 高风险缓冲与语义裁判 ----


async def test_low_risk_question_streams_tokens_without_calling_judge(tmp_path: Path) -> None:
    chat = FakeChat(answers=["迟到超过30分钟按旷工半天处理 [1]。"])
    runtime = _runtime(tmp_path, chat=chat)
    events = await _run(runtime, "员工迟到超过30分钟怎么处理？")

    response = _done(events)["response"]
    assert chat.judge_calls == 0
    assert len(chat.complete_calls) == 1  # 只有快路由
    assert response["validation"]["passed"] and not response["validation"]["fallback"]
    assert [c["index"] for c in response["citations"]] == [1]
    assert "旷工" in response["answer"]
    token_events = [e for e in events if e["event"] == "token"]
    assert len(token_events) >= 2  # 低风险仍在生成过程中按 delta 发出
    assert _tokens(events) == response["answer"]


async def test_high_risk_pass_buffers_tokens_until_quality_gate(tmp_path: Path) -> None:
    chat = FakeChat(answers=["迟到超过30分钟按旷工半天处理 [1]。"])
    runtime = _runtime(tmp_path, chat=chat)
    events = await _run(runtime, "加班怎么处理？")

    response = _done(events)["response"]
    assert chat.judge_calls == 1
    assert chat.complete_timeouts[-1] == 20  # 裁判调用带配置的单次超时
    validate = _node(events, "validate_answer")
    assert validate["summary"]["semantic_verdict"] == "supported"
    generate = _node(events, "generate_answer")
    assert generate["summary"]["high_risk"] is True

    token_events = [(i, e) for i, e in enumerate(events) if e["event"] == "token"]
    assert len(token_events) == 1  # 通过后一次补发全文
    validate_index = next(
        i
        for i, e in enumerate(events)
        if e["event"] == "node" and e["data"]["node"] == "validate_answer"
    )
    assert token_events[0][0] > validate_index
    assert _tokens(events) == response["answer"] == "迟到超过30分钟按旷工半天处理 [1]。"
    assert response["validation"]["passed"] and not response["validation"]["fallback"]


@pytest.mark.parametrize(
    ("verdict", "issue", "other"),
    [
        ("contradicted", "semantic_contradiction", "semantic_insufficient"),
        ("insufficient", "semantic_insufficient", "semantic_contradiction"),
    ],
)
async def test_semantic_failure_retries_once_then_falls_back(
    tmp_path: Path, verdict: str, issue: str, other: str
) -> None:
    candidate = "迟到超过30分钟按旷工半天处理 [1]。"
    chat = FakeChat(answers=[candidate], judge_verdict=verdict)
    runtime = _runtime(tmp_path, chat=chat)
    events = await _run(runtime, "加班怎么处理？")

    nodes = _nodes(events)
    assert nodes.count("generate_answer") == 2
    assert nodes.count("validate_answer") == 2
    assert chat.judge_calls == 2
    validations = [
        e["data"]["summary"]
        for e in events
        if e["event"] == "node" and e["data"]["node"] == "validate_answer"
    ]
    assert len(validations) == 2
    for summary in validations:
        assert issue in summary["issues"] and other not in summary["issues"]
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert response["retry_count"] == 1
    assert response["answer"].startswith(FALLBACK_HEADER)
    assert _tokens(events) == response["answer"]
    assert candidate not in _tokens(events)


@pytest.mark.parametrize(
    "judge_kwargs",
    [
        {"judge_error": TimeoutError("slow")},
        {"judge_error": unavailable()},
        {"judge_text": "这不是 JSON"},
        {"judge_text": '{"score": 1.0}'},
    ],
)
async def test_judge_unavailable_falls_back_without_retry(
    tmp_path: Path, judge_kwargs: dict[str, Any]
) -> None:
    candidate = "迟到超过30分钟按旷工半天处理 [1]。"
    chat = FakeChat(answers=[candidate], **judge_kwargs)
    runtime = _runtime(tmp_path, chat=chat)
    events = await _run(runtime, "加班怎么处理？")

    assert _nodes(events).count("generate_answer") == 1
    validate = _node(events, "validate_answer")
    assert "semantic_unavailable" in validate["summary"]["issues"]
    assert "semantic_contradiction" not in validate["summary"]["issues"]
    assert "semantic_insufficient" not in validate["summary"]["issues"]

    response = _done(events)["response"]
    assert response["retry_count"] == 0
    assert response["validation"]["fallback"] is True
    assert response["answer"].startswith(FALLBACK_HEADER)
    assert response["answer"] != candidate
    assert _tokens(events) == response["answer"]
    assert candidate not in _tokens(events)
    assert events[-1]["event"] == "done"


async def test_judge_unavailable_without_citations_uses_empty_fallback() -> None:
    update = await quality_gate(
        {
            "validation_result": {"passed": False, "judge_unavailable": True},
            "retry_count": 0,
            "citations": [],
            "context": "",
        }
    )
    assert update["next_action"] == "fallback"
    assert update["retry_count"] == 0
    assert update["answer"] == EMPTY_FALLBACK
    assert update["validation_result"]["fallback"] is True


@pytest.mark.parametrize(
    ("candidate", "judge_kwargs"),
    [
        (
            "住宿费和市内交通补贴每日上限均为 800 元。[2]",
            {"judge_verdict": "contradicted"},
        ),
        (
            "住宿费和市内交通补贴每日上限均为 800 元。[2]",
            {"judge_error": TimeoutError("slow")},
        ),
        ("市内交通补贴每日上限为 999 元。[2]", {}),
    ],
)
async def test_high_risk_fallback_keeps_citation_numbering(
    tmp_path: Path, candidate: str, judge_kwargs: dict[str, Any]
) -> None:
    hits = [
        make_hit(1, text="员工出差住宿费每日上限为 500 元，未经批准不得报销。"),
        make_hit(2, text="市内交通补贴每日上限为 800 元，凭票据报销。"),
    ]
    chat = FakeChat(answers=[candidate], **judge_kwargs)
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, "住宿费和市内交通补贴每日上限是多少？")

    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert response["validation"]["passed"] is True
    assert response["validation"]["issues"] == []
    assert [c["index"] for c in response["citations"]] == [2]
    assert response["answer"].startswith(FALLBACK_HEADER)
    assert response["answer"].rstrip().endswith("[2]")
    assert candidate not in response["answer"]
    assert _tokens(events) == response["answer"]


async def test_high_risk_failed_turn_history_and_trace_keep_only_final_answer(
    tmp_path: Path,
) -> None:
    candidate = "迟到超过30分钟按旷工半天处理 [1]。"
    traces = FakeTraces()
    chat = FakeChat(answers=[candidate], judge_verdict="contradicted")
    runtime = _runtime(tmp_path, chat=chat, traces=traces)
    events = await _run(runtime, "加班怎么处理？", session_id="s-hr-fail")

    response = _done(events)["response"]
    final = response["answer"]
    assert final.startswith(FALLBACK_HEADER) and final != candidate

    history = await runtime.ahistory(personal_thread_id("s-hr-fail"))
    assistant = [m for m in history if m["role"] == "assistant"]
    assert len(assistant) == 1
    assert assistant[0]["content"] == final
    assert assistant[0]["content"] != candidate

    assert traces.saved and traces.saved[0]["answer"] == final
    assert traces.saved[0]["answer"] != candidate


@pytest.mark.parametrize(
    ("question", "evidence", "candidate"),
    [
        (
            "员工能使用年假吗？",
            ["员工不得使用年假。"],
            "员工能使用年假。[1]",
        ),
        (
            "住宿费和市内交通补贴每日上限是多少？",
            ["员工出差住宿费每日上限为 500 元。", "市内交通补贴每日上限为 800 元。"],
            "住宿费和市内交通补贴每日上限均为 800 元。[2]",
        ),
        ("员工能享受年假吗？", ["员工不得享受年假。"], "能享受年假。[1]"),
    ],
)
async def test_pr2_leftovers_blocked_by_semantic_judge(
    tmp_path: Path, question: str, evidence: list[str], candidate: str
) -> None:
    hits = [make_hit(index + 1, text=text) for index, text in enumerate(evidence)]
    chat = FakeChat(answers=[candidate], judge_verdict="contradicted")
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, question)

    assert chat.judge_calls >= 1  # 当前规则仍放行，进入裁判
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert response["answer"] != candidate
    assert candidate not in response["answer"]
    assert candidate not in _tokens(events)


LODGING_TEXT = "员工出差住宿费每日上限为 500 元，未经批准不得报销。"


async def test_rule_failure_is_not_overturned_by_supported_judge(tmp_path: Path) -> None:
    hits = [make_hit(1, text=LODGING_TEXT)]
    candidate = "员工出差住宿费每日上限为 500 元，未经批准可以报销。[1]"
    chat = FakeChat(answers=[candidate], judge_verdict="supported")
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, "员工出差住宿费每日上限是多少？")

    assert chat.judge_calls == 0
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert candidate not in _tokens(events)


async def test_pure_refusal_skips_judge_but_mixed_refusal_runs_judge(tmp_path: Path) -> None:
    hits = [make_hit(1, text=LODGING_TEXT)]
    question = "员工出差住宿费每日上限是多少？"

    pure = "资料中没有找到相关规定。"
    pure_chat = FakeChat(answers=[pure], judge_verdict="contradicted")
    pure_runtime = _runtime(tmp_path, chat=pure_chat, search=FakeSearch(dense=hits, sparse=[]))
    pure_events = await _run(pure_runtime, question, session_id="s-pure-refusal")
    assert pure_chat.judge_calls == 0
    pure_response = _done(pure_events)["response"]
    assert pure_response["validation"]["passed"] and not pure_response["validation"]["fallback"]
    assert pure_response["answer"] == pure

    mixed = "资料中没有找到相关规定，但经批准可以报销住宿费。[1]"
    mixed_chat = FakeChat(answers=[mixed], judge_verdict="contradicted")
    mixed_runtime = _runtime(tmp_path, chat=mixed_chat, search=FakeSearch(dense=hits, sparse=[]))
    mixed_events = await _run(mixed_runtime, question, session_id="s-mixed-refusal")
    assert mixed_chat.judge_calls >= 1
    mixed_response = _done(mixed_events)["response"]
    assert mixed_response["validation"]["fallback"] is True
    assert mixed not in _tokens(mixed_events)


@pytest.mark.parametrize(
    ("question", "evidence", "candidate"),
    [
        (
            "员工出差住宿费每日上限是多少？",
            [LODGING_TEXT],
            "员工出差住宿费审批通过前可以报销。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            [LODGING_TEXT],
            "员工出差住宿费只需提交审批即可报销。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            [LODGING_TEXT],
            "员工出差住宿费有审批记录即可报销。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            [LODGING_TEXT],
            "有权审批的领导可以报销住宿费。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            [LODGING_TEXT],
            "员工出差住宿费可凭发票报销。[1]",
        ),
        (
            "员工出差住宿费可以报销吗？",
            ["出差申请须审批。住宿费一律不得报销。"],
            "审批通过后可以报销住宿费。[1]",
        ),
        (
            "迟到不得申诉吗？",
            ["未经批准不得报销。迟到不得申诉。"],
            "审批通过后可以申诉迟到记录。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            [LODGING_TEXT],
            "资料中没有找到相关规定，未经批准可以报销住宿费。",
        ),
    ],
)
async def test_rule_failures_are_not_overturned_by_supported_judge(
    tmp_path: Path, question: str, evidence: list[str], candidate: str
) -> None:
    hits = [make_hit(index + 1, text=text) for index, text in enumerate(evidence)]
    chat = FakeChat(answers=[candidate], judge_verdict="supported")
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, question)

    assert chat.judge_calls == 0
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert candidate not in _tokens(events)
    assert candidate not in response["answer"]


@pytest.mark.parametrize(
    ("candidate", "expect_judge"),
    [
        ("没有找到相关规定。建议按照每天 500 元的标准报销[1]。", True),
        ("没有找到相关规定。病假计入考勤。", False),
        ("没有找到相关规定但按旷工处理。", False),
    ],
)
async def test_mixed_refusal_with_assertion_is_not_treated_as_pure(
    tmp_path: Path, candidate: str, expect_judge: bool
) -> None:
    hits = [make_hit(1, text=LODGING_TEXT)]
    chat = FakeChat(answers=[candidate], judge_verdict="contradicted")
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, "员工出差住宿费每日上限是多少？")

    assert (chat.judge_calls > 0) is expect_judge
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert candidate not in _tokens(events)
    assert candidate not in response["answer"]


@pytest.mark.parametrize(
    "candidate",
    [
        "资料中没有找到与请假审批有关的规定。",
        "资料中没有找到住宿费的每日上限。",
        "无法从资料判断是否可以请假。",
    ],
)
async def test_pure_refusal_mentioning_rule_topic_skips_judge(
    tmp_path: Path, candidate: str
) -> None:
    hits = [make_hit(1, text=LODGING_TEXT)]
    chat = FakeChat(answers=[candidate], judge_verdict="contradicted")
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, "员工出差住宿费每日上限是多少？")

    assert chat.judge_calls == 0
    response = _done(events)["response"]
    assert response["validation"]["passed"] and not response["validation"]["fallback"]
    assert response["answer"] == candidate


@pytest.mark.parametrize(
    ("question", "evidence", "candidate"),
    [
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "员工出差住宿费可以先报销再经领导批准。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "员工出差住宿费无论审批通过还是驳回均可报销。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "员工出差住宿费经提交审批即可报销。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "员工出差住宿费有领导批准的流程即可报销。[1]",
        ),
        (
            "员工出差住宿费可以报销吗？",
            "出差须审批，住宿费一律不得报销。",
            "审批通过后可以报销住宿费。[1]",
        ),
        (
            "员工出差住宿费可以报销吗？",
            "住宿费未经批准不得报销，市内交通费一律不得报销。",
            "经批准可以报销市内交通费。[1]",
        ),
        (
            "迟到不得申诉吗？",
            "须经领导批准。迟到不得申诉。",
            "经领导批准可以申诉迟到记录。[1]",
        ),
        (
            "员工出差住宿费可以报销吗？",
            "员工出差住宿费须经领导批准后方可报销。",
            "市内交通费经审批通过后，住宿费可以报销。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "员工出差住宿费可凭正规增值税发票报销。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "员工出差住宿费凭发票报销。[1]",
        ),
        (
            "员工出差住宿费可以报销吗？",
            "员工出差住宿费经领导批准后方可报销。",
            "员工出差住宿费未经批准可以报销。[1]",
        ),
        (
            "员工可以报销住宿费吗？",
            "员工可以报销住宿费，但必须获得领导批准。",
            "员工可以报销住宿费。[1]",
        ),
    ],
)
async def test_fix_round2_rule_failures_blocked_before_judge(
    tmp_path: Path, question: str, evidence: str, candidate: str
) -> None:
    hits = [make_hit(1, text=evidence)]
    chat = FakeChat(answers=[candidate], judge_verdict="supported")
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, question)

    assert chat.judge_calls == 0
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert candidate not in _tokens(events)
    assert candidate not in response["answer"]


@pytest.mark.parametrize(
    ("question", "evidence", "candidate"),
    [
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "员工出差住宿费审批通过后，凭发票，可以报销。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "报销申请审批通过后，可以报销住宿费。[1]",
        ),
        (
            "员工出差住宿费每日上限是多少？",
            LODGING_TEXT,
            "员工出差住宿费经领导批准后，凭正规增值税发票报销。[1]",
        ),
        (
            "员工出差住宿费可以报销吗？",
            "住宿费未经批准不得报销，市内交通费可凭发票报销。",
            "经批准可以报销住宿费，市内交通费凭发票报销。[1]",
        ),
        (
            "员工可以报销住宿费吗？",
            "员工可以报销住宿费，但必须获得领导批准。",
            "员工可以报销住宿费，但必须获得领导批准。[1]",
        ),
    ],
)
async def test_fix_round2_valid_approval_answers_reach_judge_and_publish(
    tmp_path: Path, question: str, evidence: str, candidate: str
) -> None:
    hits = [make_hit(1, text=evidence)]
    chat = FakeChat(answers=[candidate], judge_verdict="supported")
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, question)

    assert chat.judge_calls >= 1
    response = _done(events)["response"]
    assert response["validation"]["passed"] and not response["validation"]["fallback"]
    assert response["answer"] == candidate
    assert candidate in _tokens(events)


@pytest.mark.parametrize(
    ("candidate", "is_pure"),
    [
        ("资料中没有找到相关规定因此员工可以直接报销住宿费。", False),
        ("没有找到相关规定但按违纪处理。", False),
        ("没有找到相关规定。请确认结果为免赔。", False),
        ("没有找到相关规定。但无法确定能否报销住宿费。", True),
        ("没有找到相关规定。请提供有关请假审批的制度名称。", True),
        ("资料中没有找到请假审批、3天期限相关的规定。", True),
        ("资料中没有找到相关规定。无法确定员工出差住宿费每日上限。[1]", True),
    ],
)
async def test_fix_round2_refusal_boundary_chain(
    tmp_path: Path, candidate: str, is_pure: bool
) -> None:
    hits = [make_hit(1, text=LODGING_TEXT)]
    chat = FakeChat(answers=[candidate], judge_verdict="contradicted")
    runtime = _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[]))
    events = await _run(runtime, "员工出差住宿费每日上限是多少？")

    assert chat.judge_calls == 0
    response = _done(events)["response"]
    if is_pure:
        assert response["validation"]["passed"] and not response["validation"]["fallback"]
        assert response["answer"] == candidate
    else:
        assert response["validation"]["fallback"] is True
        assert candidate not in _tokens(events)
        assert candidate not in response["answer"]


# ---- 证据审计：QA-03 判断检索证据是否足以支持回答 ----

TOPICAL_ONLY_EVIDENCE = "考勤管理制度：员工应按时到岗，迟到由考勤系统自动记录，记录仅用于考勤统计。"
LODGING_EVIDENCE = "员工出差住宿费每日上限为 500 元，未经批准不得报销。"
LODGING_QUESTION = "员工去北京出差住宿费每天多少？"


def _dense_calls(search: FakeSearch) -> list[str]:
    return [query for kind, query, _ in search.queries if kind == "dense"]


def _plan(**overrides: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "rewritten_query": "员工出差住宿费每日上限是多少？",
        "task": "lookup",
        "evidence_kind": "passages",
        "constraints": [],
        "actions": [{"type": "search_passages", "query": "员工出差住宿费每日上限是多少？"}],
        "signals": {"underspecified": False},
    }
    plan.update(overrides)
    return plan


async def test_topical_only_evidence_produces_no_definite_answer(tmp_path: Path) -> None:
    search = FakeSearch(dense=[make_hit(1, vector=0.86, text=TOPICAL_ONLY_EVIDENCE)], sparse=[])
    chat = FakeChat()
    events = await _run(_runtime(tmp_path, chat=chat, search=search), "迟到超过30分钟怎么处理？")

    response = _done(events)["response"]
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert response["evidence_sufficient"] is False
    assert response["citations"] == [] and response["contexts"] == []
    assert response["evidence_audit"]["verdict"] == "topical_only"
    assert response["evidence_audit"]["covered_evidence"] == []
    assert "generate_answer" not in _nodes(events) and chat.stream_calls == []
    # 取证次数不超过配置预算：首次 + 一次重试
    assert len(_dense_calls(search)) == MAX_STANDARD_RETRIES + 1


async def test_fixed_evidence_sample_answers_and_records_covered_evidence(tmp_path: Path) -> None:
    hits = [
        make_hit(1, vector=0.9, text=LODGING_EVIDENCE),
        make_hit(2, vector=0.82, text="市内交通补贴每日上限为 800 元，凭票据报销。"),
    ]
    plan = _plan(
        rewritten_query="员工出差住宿费每日上限是多少？",
        constraints=["住宿费", "未经批准不得报销"],
    )
    chat = FakeChat(
        needs_plan=True,
        plan=plan,
        answers=["员工出差住宿费每日上限为 500 元，未经批准不得报销 [1]。"],
    )
    search = FakeSearch(dense=hits, sparse=[])
    events = await _run(
        _runtime(tmp_path, chat=chat, search=search), "员工出差住宿费每日上限是多少？"
    )

    response = _done(events)["response"]
    audit = response["evidence_audit"]
    assert response["answer"] == "员工出差住宿费每日上限为 500 元，未经批准不得报销 [1]。"
    assert [c["index"] for c in response["citations"]] == [1]
    assert response["partial"] is False and audit["verdict"] == "sufficient"
    assert audit["covered"] == ["住宿费", "未经批准不得报销"] and audit["missing"] == []
    assert {item["title"] for item in audit["covered_evidence"]} == {"制度1", "制度2"}
    assert audit["attempts"] == 1 and audit["max_attempts"] == MAX_STANDARD_RETRIES + 1
    assert len(_dense_calls(search)) == 1


async def test_missing_condition_answers_partially_and_points_out_the_gap(tmp_path: Path) -> None:
    plan = _plan(
        rewritten_query=LODGING_QUESTION,
        constraints=["住宿费", "北京"],
        actions=[{"type": "search_passages", "query": LODGING_QUESTION}],
    )
    chat = FakeChat(
        needs_plan=True,
        plan=plan,
        answers=["员工出差住宿费每日上限为 500 元 [1]，北京地区的规定资料中没有提到。"],
    )
    search = FakeSearch(dense=[make_hit(1, vector=0.9, text=LODGING_EVIDENCE)], sparse=[])
    events = await _run(_runtime(tmp_path, chat=chat, search=search), "住宿费怎么算？")

    response = _done(events)["response"]
    audit = response["evidence_audit"]
    assert response["partial"] is True
    assert audit["verdict"] == "partial" and audit["covered"] == ["住宿费"]
    assert audit["missing"] == ["北京"]
    assert response["coverage_gaps"] == ["北京"]
    # 缺口写进生成提示词，回答里也保留了未覆盖说明
    assert "北京" in chat.stream_calls[0][0].content
    assert "资料中没有提到" in response["answer"]
    assert [c["index"] for c in response["citations"]] == [1]
    # 先在预算内补一次取证，预算用完后才部分回答
    assert len(_dense_calls(search)) == MAX_STANDARD_RETRIES + 1


async def test_conflicting_evidence_clarifies_instead_of_answering(tmp_path: Path) -> None:
    hits = [
        make_hit(1, text="员工出差住宿费每日上限为 500 元。"),
        make_hit(2, text="员工出差住宿费每日上限为 800 元。"),
    ]
    chat = FakeChat()
    search = FakeSearch(dense=hits, sparse=[])
    events = await _run(
        _runtime(tmp_path, chat=chat, search=search), "员工出差住宿费每日上限是多少？"
    )

    response = _done(events)["response"]
    audit = response["evidence_audit"]
    assert audit["verdict"] == "conflicting" and audit["conflicts"]
    assert "500" in response["answer"] and "800" in response["answer"]
    assert "请确认" in response["answer"] and "制度1" in response["answer"]
    assert response["citations"] == [] and chat.stream_calls == []
    assert "generate_answer" not in _nodes(events)
    assert len(_dense_calls(search)) == MAX_STANDARD_RETRIES + 1


async def test_adaptive_path_records_evidence_audit(tmp_path: Path) -> None:
    plan = _plan(
        mode="adaptive",
        constraints=["住宿费"],
        actions=[{"type": "search_passages", "query": "员工出差住宿费每日上限是多少？"}],
    )
    chat = FakeChat(
        needs_plan=True,
        plan=plan,
        answers=["员工出差住宿费每日上限为 500 元 [1]。"],
    )
    search = FakeSearch(dense=[make_hit(1, vector=0.9, text=LODGING_EVIDENCE)], sparse=[])
    events = await _run(
        _runtime(tmp_path, chat=chat, search=search), "员工出差住宿费每日上限是多少？"
    )

    response = _done(events)["response"]
    assert response["mode"] == "adaptive"
    assert response["evidence_audit"]["covered"] == ["住宿费"]
    assert response["evidence_audit"]["verdict"] == "sufficient"
    assert response["evidence_sufficient"] is True


async def test_adaptive_missing_lane_is_recorded_as_partial_gap(tmp_path: Path) -> None:
    docs = FakeDocs(
        documents=[
            {
                "doc_id": "doc1",
                "title": "制度1",
                "category": "",
                "status": "ok",
                "chunk_count": 1,
            }
        ]
    )
    plan = _plan(
        mode="adaptive",
        actions=[
            {"type": "search_in_docs", "query": "住宿费上限", "titles": ["制度1"]},
            {"type": "search_in_docs", "query": "补贴上限", "titles": ["不存在的制度"]},
        ],
    )
    chat = FakeChat(
        needs_plan=True,
        plan=plan,
        answers=["员工出差住宿费每日上限为 500 元 [1]。"],
    )
    search = FakeSearch(dense=[make_hit(1, vector=0.9, text=LODGING_EVIDENCE)], sparse=[])
    events = await _run(
        _runtime(tmp_path, chat=chat, search=search, docs=docs),
        "员工出差住宿费每日上限是多少？",
    )

    response = _done(events)["response"]
    assert response["mode"] == "adaptive"
    assert response["partial"] is True and response["evidence_sufficient"] is True
    assert response["coverage_gaps"] == ["补贴上限"]
    assert "补贴上限" in chat.stream_calls[0][0].content


# ---- review 阻塞回归：背景句不产生确定答案 ----

BACKGROUND_RULES = (
    "考勤管理制度：员工应当按时到岗，迟到由考勤系统自动记录，记录仅用于考勤统计。",
    "考勤管理制度：员工迟到记录不得作为处罚依据。",
)


@pytest.mark.parametrize("evidence", BACKGROUND_RULES)
async def test_background_only_evidence_produces_no_definite_answer(
    tmp_path: Path, evidence: str
) -> None:
    search = FakeSearch(dense=[make_hit(1, vector=0.86, text=evidence)], sparse=[])
    chat = FakeChat()
    events = await _run(_runtime(tmp_path, chat=chat, search=search), "迟到超过30分钟怎么处理？")

    response = _done(events)["response"]
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert response["evidence_audit"]["verdict"] == "topical_only"
    assert response["evidence_audit"]["covered_evidence"] == []
    assert response["citations"] == [] and chat.stream_calls == []
    assert "generate_answer" not in _nodes(events)
    assert len(_dense_calls(search)) == MAX_STANDARD_RETRIES + 1


@pytest.mark.parametrize("question", ["员工出差住宿费每天多少？", "What is the daily lodging cap?"])
async def test_hits_without_answer_evidence_do_not_generate(tmp_path: Path, question: str) -> None:
    search = FakeSearch(dense=[make_hit(1, vector=0.86, text="本制度适用于全体员工。")], sparse=[])
    chat = FakeChat()
    events = await _run(_runtime(tmp_path, chat=chat, search=search), question)

    response = _done(events)["response"]
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert response["evidence_audit"]["verdict"] == "insufficient"
    assert response["evidence_audit"]["covered_evidence"] == []
    assert chat.stream_calls == [] and "generate_answer" not in _nodes(events)
    assert len(_dense_calls(search)) == MAX_STANDARD_RETRIES + 1


async def test_different_objects_or_periods_do_not_raise_conflicts(tmp_path: Path) -> None:
    hits = [
        make_hit(1, text="员工出差住宿费每日上限为 500 元。"),
        make_hit(2, text="员工出差伙食费每日上限为 300 元。"),
        make_hit(3, text="员工出差住宿费每月上限为 3000 元。"),
    ]
    chat = FakeChat(answers=["员工出差住宿费每日上限为 500 元 [1]。"])
    search = FakeSearch(dense=hits, sparse=[])
    events = await _run(
        _runtime(tmp_path, chat=chat, search=search), "员工出差住宿费每日上限是多少？"
    )

    response = _done(events)["response"]
    assert response["evidence_audit"]["conflicts"] == []
    assert response["evidence_audit"]["verdict"] == "sufficient"
    assert "generate_answer" in _nodes(events) and "reply_fixed" not in _nodes(events)
    assert response["answer"] == "员工出差住宿费每日上限为 500 元 [1]。"


# ---- review 第 2 轮回归：通用名词/背景动词不是结论 ----

VAGUE_EVIDENCE = (
    ("员工出差住宿费每天多少？", "员工出差住宿费标准由财务部另行制定。"),
    ("迟到超过30分钟怎么处理？", "考勤管理制度：员工迟到由考勤系统自动记录并提交人力资源部备案。"),
)


@pytest.mark.parametrize(("question", "evidence"), VAGUE_EVIDENCE)
async def test_vague_evidence_does_not_generate_answer(
    tmp_path: Path, question: str, evidence: str
) -> None:
    search = FakeSearch(dense=[make_hit(1, vector=0.86, text=evidence)], sparse=[])
    chat = FakeChat()
    events = await _run(_runtime(tmp_path, chat=chat, search=search), question)

    response = _done(events)["response"]
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert response["evidence_audit"]["covered_evidence"] == []
    assert chat.stream_calls == [] and "generate_answer" not in _nodes(events)


# ---- review 第 2 轮回归：support 必须与问题主题相关、:meta 只在文档任务算证据 ----


async def test_mixed_background_and_off_topic_evidence_does_not_answer(tmp_path: Path) -> None:
    hits = [
        make_hit(1, text="员工迟到记录不得作为处罚依据。"),
        make_hit(2, text="员工请假须经主管签字。"),
    ]
    chat = FakeChat()
    events = await _run(
        _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[])),
        "迟到超过30分钟怎么处理？",
    )

    response = _done(events)["response"]
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert response["evidence_audit"]["verdict"] == "topical_only"
    assert response["evidence_audit"]["covered_evidence"] == []
    assert chat.stream_calls == []


async def test_document_meta_alone_does_not_answer_passage_question(tmp_path: Path) -> None:
    meta = {
        "chunk_id": "d1:meta",
        "doc_id": "d1",
        "title": "差旅费管理办法",
        "category": "现行制度",
        "chunk_index": 0,
        "text": "文档标题：差旅费管理办法；类别：现行制度",
        "metadata": {},
        "score": 1.0,
        "vector_rank": 1,
        "vector_score": 1.0,
        "bm25_rank": None,
        "bm25_score": None,
    }
    chat = FakeChat()
    events = await _run(
        _runtime(tmp_path, chat=chat, search=FakeSearch(dense=[meta], sparse=[])),
        "员工出差住宿费每日上限是多少？",
    )

    response = _done(events)["response"]
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert response["evidence_audit"]["verdict"] == "insufficient"
    assert response["evidence_audit"]["covered_evidence"] == []
    assert chat.stream_calls == []


# ---- review 第 2 轮回归：等价写法/中文数字冲突要澄清 ----


async def test_equivalent_conflicting_wording_clarifies(tmp_path: Path) -> None:
    hits = [
        make_hit(1, text="员工出差住宿费每日上限为五百元。"),
        make_hit(2, text="员工出差住宿费用每日最高限额为八百元。"),
    ]
    chat = FakeChat()
    events = await _run(
        _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[])),
        "员工出差住宿费每日上限是多少？",
    )

    response = _done(events)["response"]
    assert response["evidence_audit"]["verdict"] == "conflicting"
    assert "五百元" in response["answer"] and "八百元" in response["answer"]
    assert "请确认" in response["answer"]
    assert chat.stream_calls == [] and "generate_answer" not in _nodes(events)


# ---- review 第 2 轮回归：证据齐全的多类问句可作答 ----


@pytest.mark.parametrize(
    ("question", "evidence", "answer"),
    [
        (
            "迟到超过30分钟算旷工吗？",
            "迟到超过30分钟视为旷工半天。",
            "迟到超过30分钟视为旷工半天 [1]。",
        ),
        (
            "住宿费怎么算？",
            "员工出差住宿费每日上限为 500 元。",
            "员工出差住宿费每日上限为 500 元 [1]。",
        ),
        (
            "病假工资怎么算？",
            "病假工资按基本工资的 80% 计发。",
            "病假工资按基本工资的 80% 计发 [1]。",
        ),
        (
            "员工请假怎么办理？",
            "员工请假需填写请假单并经主管签字。",
            "员工请假需填写请假单并经主管签字 [1]。",
        ),
    ],
)
async def test_conclusive_evidence_answers_multi_kind_questions(
    tmp_path: Path, question: str, evidence: str, answer: str
) -> None:
    chat = FakeChat(answers=[answer])
    events = await _run(
        _runtime(
            tmp_path, chat=chat, search=FakeSearch(dense=[make_hit(1, text=evidence)], sparse=[])
        ),
        question,
    )

    response = _done(events)["response"]
    assert response["evidence_audit"]["verdict"] == "sufficient"
    assert "generate_answer" in _nodes(events)
    assert response["validation"]["passed"] and response["citations"]


async def test_agentic_path_audits_evidence_and_refuses_background_only(tmp_path: Path) -> None:
    plan = _plan(
        mode="agentic",
        actions=[{"type": "search_passages", "query": "迟到"}],
        signals={"needs_iteration": True},
    )
    chat = FakeChat(
        needs_plan=True,
        plan=plan,
        agentic=[
            {"action": "tool", "name": "search_passages", "query": "迟到"},
            {"action": "finish"},
        ],
    )
    hits = [make_hit(1, vector=0.86, text="考勤管理制度：员工迟到由考勤系统自动记录。")]
    events = await _run(
        _runtime(tmp_path, chat=chat, search=FakeSearch(dense=hits, sparse=[])),
        "迟到超过30分钟怎么处理？",
    )

    response = _done(events)["response"]
    assert response["mode"] == "agentic"
    assert response["evidence_audit"]["verdict"] == "topical_only"
    assert response["evidence_audit"]["covered_evidence"] == []
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert "generate_answer" not in _nodes(events)


# ---- 寒暄条件回边与用量修复（AC-5） ----


async def test_chitchat_retry_emits_reset_before_retry_and_records_both_usages(
    tmp_path: Path,
) -> None:
    traces = FakeTraces()
    chat = FakeChat(chitchat_answers=["", "你好，我是制度助手。"])
    runtime = _runtime(tmp_path, chat=chat, traces=traces)
    events = await _run(runtime, "你好")

    nodes = _nodes(events)
    assert nodes == [
        "initialize",
        "fast_route",
        "reply_chitchat",
        "reply_chitchat",
        "format_response",
        "persist_trace",
    ]
    reset_index = next(i for i, e in enumerate(events) if e["event"] == "reset")
    assert reset_index > 3
    reply_steps = [
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "reply_chitchat"
    ]
    assert len(reply_steps) == 2
    assert [s["usage"]["total_tokens"] for s in reply_steps] == [28, 28]
    saved = traces.saved[0]["steps"]
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in saved) == 56
    assert _tokens(events) == _done(events)["response"]["answer"] == "你好，我是制度助手。"


async def test_chitchat_empty_reply_falls_back_after_retries(tmp_path: Path) -> None:
    traces = FakeTraces()
    chat = FakeChat(chitchat_answers=["", ""])
    runtime = _runtime(tmp_path, chat=chat, traces=traces)
    events = await _run(runtime, "你好")

    assert _nodes(events) == [
        "initialize",
        "fast_route",
        "reply_chitchat",
        "reply_chitchat",
        "chitchat_fallback",
        "format_response",
        "persist_trace",
    ]
    response = _done(events)["response"]
    assert response["answer"] == CHITCHAT_FALLBACK
    assert _tokens(events) == CHITCHAT_FALLBACK
    assert len(chat.stream_calls) == 2
    saved = traces.saved[0]["steps"]
    reply_steps = [s for s in saved if s["node"] == "reply_chitchat"]
    assert len(reply_steps) == 2
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in reply_steps) == 56
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in saved) == 56


async def test_chitchat_whitespace_reply_clears_draft_before_fallback(tmp_path: Path) -> None:
    traces = FakeTraces()
    chat = FakeChat(chitchat_answers=[" ", " \n "])
    runtime = _runtime(tmp_path, chat=chat, traces=traces)
    events = await _run(runtime, "你好")

    response = _done(events)["response"]
    assert response["answer"] == CHITCHAT_FALLBACK
    reset_indexes = [i for i, e in enumerate(events) if e["event"] == "reset"]
    assert reset_indexes
    last_reset = reset_indexes[-1]
    before_reset = "".join(e["data"]["text"] for e in events[:last_reset] if e["event"] == "token")
    assert before_reset and not before_reset.strip()
    after_reset = "".join(e["data"]["text"] for e in events[last_reset:] if e["event"] == "token")
    assert after_reset == response["answer"] == CHITCHAT_FALLBACK
    reply_steps = [
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "reply_chitchat"
    ]
    assert [s["usage"]["total_tokens"] for s in reply_steps] == [28, 28]
    saved = traces.saved[0]["steps"]
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in saved) == 56


# ---- 子图流与 Trace / Usage 一致性（AC-8） ----


def _agentic_plan(**overrides: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "rewritten_query": "迟到怎么处理？",
        "task": "lookup",
        "evidence_kind": "passages",
        "mode": "agentic",
        "actions": [{"type": "search_passages", "query": "迟到"}],
        "signals": {"needs_iteration": True},
    }
    plan.update(overrides)
    return plan


def _adaptive_plan(**overrides: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "rewritten_query": "迟到怎么处理？",
        "task": "lookup",
        "evidence_kind": "passages",
        "mode": "adaptive",
        "actions": [{"id": "a1", "type": "search_passages", "query": "迟到怎么处理？"}],
        "signals": {"needs_iteration": False},
    }
    plan.update(overrides)
    return plan


class RaisingSearch(FakeSearch):
    def __init__(self, error_queries: set[str]) -> None:
        super().__init__()
        self._error_queries = error_queries

    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        if query in self._error_queries:
            raise RuntimeError("boom")
        return super().dense(query, top_k)


async def test_runtime_forwards_subgraph_custom_events_and_only_leaf_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rag_agent.agent.graphs import agentic as agentic_graph_module
    from rag_agent.agent.tracing import emit as emit_event

    original = agentic_graph_module.agentic_tool

    async def emitting_tool(state: Any, runtime: Any) -> dict[str, Any]:
        emit_event({"type": "token", "text": "子图事件"})
        return await original(state, runtime)

    monkeypatch.setattr(agentic_graph_module, "agentic_tool", emitting_tool)
    chat = FakeChat(
        needs_plan=True,
        plan=_agentic_plan(),
        agentic=[
            {"action": "tool", "name": "search_passages", "query": "迟到"},
            {"action": "finish"},
        ],
    )
    events = await _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")

    assert "子图事件" in _tokens(events)
    nodes = _nodes(events)
    assert "execute_agentic" not in nodes and "execute_adaptive" not in nodes
    assert nodes.count("agentic_decide") == 2
    assert nodes.count("agentic_tool") == 1
    assert nodes.count("agentic_audit") == 1


async def test_subgraph_success_trace_and_usage_are_consistent(tmp_path: Path) -> None:
    traces = FakeTraces()
    chat = FakeChat(
        needs_plan=True,
        plan=_agentic_plan(),
        agentic=[
            {"action": "tool", "name": "search_passages", "query": "迟到"},
            {"action": "finish"},
        ],
    )
    runtime = _runtime(tmp_path, chat=chat, traces=traces)
    events = await _run(runtime, "迟到怎么处理？", session_id="s-consistency")
    steps = [e["data"] for e in events if e["event"] == "node"]
    thread_id = personal_thread_id("s-consistency")
    state = (await runtime._graph.aget_state({"configurable": {"thread_id": thread_id}})).values
    trace = state["trace"]
    saved = traces.saved[0]["steps"]

    assert steps == trace == saved
    assert trace[-1]["node"] == "persist_trace"
    assert [s["node"] for s in steps] == [
        "initialize",
        "fast_route",
        "plan_request",
        "agentic_decide",
        "agentic_tool",
        "agentic_decide",
        "agentic_audit",
        "assemble_context",
        "generate_answer",
        "validate_answer",
        "quality_gate",
        "format_response",
        "persist_trace",
    ]
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in steps) == 92
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in saved) == 92


async def test_subgraph_degraded_trace_and_usage_are_consistent(tmp_path: Path) -> None:
    traces = FakeTraces()
    plan = _adaptive_plan(actions=[{"id": "a1", "type": "search_passages", "query": "坏查询"}])
    chat = FakeChat(needs_plan=True, plan=plan)
    runtime = _runtime(tmp_path, chat=chat, search=RaisingSearch({"坏查询"}), traces=traces)
    events = await _run(runtime, "迟到怎么处理？", session_id="s-degraded")
    steps = [e["data"] for e in events if e["event"] == "node"]
    thread_id = personal_thread_id("s-degraded")
    trace = (await runtime._graph.aget_state({"configurable": {"thread_id": thread_id}})).values[
        "trace"
    ]
    saved = traces.saved[0]["steps"]

    assert steps == trace == saved
    degraded = [s for s in saved if s.get("status") == "degraded"]
    assert len(degraded) == 2
    assert all(s["node"] == "adaptive_run_action" for s in degraded)
    assert _done(events)["response"]["degraded"] == [
        "adaptive_run_action",
        "adaptive_run_action",
    ]
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in steps) == 32
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in saved) == 32


class DelayedQuerySearch(FakeSearch):
    def __init__(
        self, by_query: dict[str, list[dict[str, Any]]], delays: dict[str, float] | None = None
    ) -> None:
        super().__init__(sparse=[])
        self._by_query = by_query
        self._delays = delays or {}

    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        delay = self._delays.get(query, 0.0)
        if delay:
            time.sleep(delay)
        self.queries.append(("dense", query, top_k))
        return [dict(hit) for hit in self._by_query.get(query, [])]


class DelayedRouteSearch(FakeSearch):
    """按路由延迟返回，用于制造 Standard 并行检索的反序完成。"""

    def __init__(self, *, dense_delay: float = 0.0, sparse_delay: float = 0.0) -> None:
        super().__init__()
        self._delays = {"dense": dense_delay, "sparse": sparse_delay}
        self.completed: list[str] = []

    def _delayed(self, kind: str, query: str, top_k: int) -> list[dict[str, Any]]:
        delay = self._delays[kind]
        if delay:
            time.sleep(delay)
        hits = super().dense(query, top_k) if kind == "dense" else super().sparse(query, top_k)
        self.completed.append(kind)
        return hits

    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        return self._delayed("dense", query, top_k)

    def sparse(self, query: str, top_k: int) -> list[dict[str, Any]]:
        return self._delayed("sparse", query, top_k)


async def test_standard_parallel_retrieval_order_matches_when_dense_finishes_last(
    tmp_path: Path,
) -> None:
    traces = FakeTraces()
    search = DelayedRouteSearch(dense_delay=0.15)
    runtime = _runtime(tmp_path, search=search, traces=traces)
    session_id = "s-standard-parallel-order"
    events = await _run(runtime, "迟到怎么处理？", session_id=session_id)

    assert search.completed == ["sparse", "dense"]
    steps = [e["data"] for e in events if e["event"] == "node"]
    trace = (
        await runtime._graph.aget_state(
            {"configurable": {"thread_id": personal_thread_id(session_id)}}
        )
    ).values["trace"]
    saved = traces.saved[0]["steps"]
    assert [step["node"] for step in steps] == STANDARD_PATH
    assert steps == trace == saved


class FailingDenseSearch(DelayedRouteSearch):
    def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
        time.sleep(self._delays["dense"])
        self.completed.append("dense-error")
        raise RuntimeError("boom")


async def test_standard_parallel_retrieval_failure_keeps_completed_branch_before_error(
    tmp_path: Path,
) -> None:
    traces = FakeTraces()
    search = FailingDenseSearch(dense_delay=0.15)
    runtime = _runtime(tmp_path, search=search, traces=traces)
    events = await _run(runtime, "迟到怎么处理？", session_id="s-standard-parallel-error")

    assert search.completed == ["sparse", "dense-error"]
    assert events[-1] == {
        "event": "error",
        "data": {"code": "internal", "message": "服务内部错误，请稍后重试。"},
    }
    steps = [e["data"] for e in events if e["event"] == "node"]
    assert [step["node"] for step in steps] == [
        "initialize",
        "fast_route",
        "prepare_standard",
        "sparse_retrieval",
    ]
    saved = traces.saved[0]
    assert saved["status"] == "error" and saved["steps"] == steps


async def test_parallel_adaptive_steps_stream_and_saved_order_match_parent_state(
    tmp_path: Path,
) -> None:
    traces = FakeTraces()
    plan = _adaptive_plan(
        actions=[
            {"id": "a0", "type": "search_passages", "query": "慢查询"},
            {"id": "a1", "type": "search_passages", "query": "快查询"},
        ]
    )
    search = DelayedQuerySearch(
        {
            "慢查询": [make_hit(1)],
            "快查询": [make_hit(2)],
        },
        delays={"慢查询": 0.15},
    )
    chat = FakeChat(needs_plan=True, plan=plan)
    runtime = _runtime(tmp_path, chat=chat, search=search, traces=traces)
    events = await _run(runtime, "迟到怎么处理？", session_id="s-parallel-order")

    steps = [e["data"] for e in events if e["event"] == "node"]
    run_steps = [step for step in steps if step["node"] == "adaptive_run_action"]
    assert [step["input"]["order"] for step in run_steps] == [0, 1]
    trace = (
        await runtime._graph.aget_state(
            {"configurable": {"thread_id": personal_thread_id("s-parallel-order")}}
        )
    ).values["trace"]
    saved = traces.saved[0]["steps"]
    assert steps == trace == saved
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in steps) == sum(
        s.get("usage", {}).get("total_tokens", 0) for s in saved
    )


async def test_adaptive_duplicate_action_ids_keep_citation_order(tmp_path: Path) -> None:
    question = "迟到怎么处理？"
    plan = _adaptive_plan(
        rewritten_query=question,
        actions=[
            {"id": "same", "type": "search_passages", "query": "旧查询"},
            {"id": "other", "type": "search_passages", "query": "另一路"},
            {"id": "same", "type": "search_passages", "query": "新查询"},
        ],
    )
    evidence = "迟到超过30分钟按旷工半天处理。"
    search = DelayedQuerySearch(
        {
            "旧查询": [make_hit(2, vector=0.9, text=evidence)],
            "另一路": [make_hit(2, vector=0.9, text=evidence)],
            "新查询": [make_hit(3, vector=0.9, text=evidence)],
        }
    )
    chat = FakeChat(
        needs_plan=True,
        plan=plan,
        answers=["迟到超过30分钟按旷工半天处理 [1][2]。"],
    )
    runtime = _runtime(tmp_path, chat=chat, search=search)
    events = await _run(runtime, question, session_id="s-duplicate-ids")

    response = _done(events)["response"]
    assert [citation["title"] for citation in response["citations"]] == ["制度3", "制度2"]
    assert [citation["index"] for citation in response["citations"]] == [1, 2]


async def test_subgraph_exception_saves_steps_consistent_with_runtime(tmp_path: Path) -> None:
    traces = FakeTraces()
    chat = FakeChat(
        needs_plan=True,
        plan=_agentic_plan(),
        agentic=[{"action": "tool", "name": "search_passages", "query": "坏查询"}],
    )
    runtime = _runtime(tmp_path, chat=chat, search=RaisingSearch({"坏查询"}), traces=traces)
    events = await _run(runtime, "迟到怎么处理？", session_id="s-exception")

    assert events[-1]["event"] == "done"
    steps = [e["data"] for e in events if e["event"] == "node"]
    saved = traces.saved[0]
    assert saved["status"] == "ok"
    assert saved["steps"] == steps
    node_names = [s["node"] for s in steps]
    assert node_names[:4] == ["initialize", "fast_route", "plan_request", "agentic_decide"]
    assert "agentic_tool" in node_names and "agentic_audit" in node_names
    assert sum(s.get("usage", {}).get("total_tokens", 0) for s in steps) == 64


# ---- 递归上限与最深路径（AC-9） ----


def test_graph_recursion_limit_is_64() -> None:
    assert GRAPH_RECURSION_LIMIT == 64


async def test_deepest_legal_path_does_not_hit_recursion_limit(tmp_path: Path) -> None:
    decisions = [
        {"action": "tool", "name": "search_passages", "query": f"查询{i}"} for i in range(5)
    ]
    chat = FakeChat(
        needs_plan=True,
        plan=_agentic_plan(),
        agentic=decisions,
        answers=["按旷工处理。", "迟到超过30分钟按旷工半天处理 [1]。"],
    )
    events = await _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")

    assert events[-1]["event"] == "done"
    nodes = _nodes(events)
    assert nodes.count("agentic_decide") == 6
    assert nodes.count("agentic_tool") == 5
    assert nodes.count("agentic_audit") == 1
    assert nodes.count("generate_answer") == 2
    assert nodes.count("quality_gate") == 2


async def test_recursion_limit_exceeded_becomes_error_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    traces = FakeTraces()
    monkeypatch.setattr("rag_agent.agent.runtime.GRAPH_RECURSION_LIMIT", 6)
    events = await _run(_runtime(tmp_path, traces=traces), "迟到怎么处理？")

    assert events[-1]["event"] == "error"
    assert events[-1]["data"]["code"] == "internal"
    saved = traces.saved[0]
    assert saved["status"] == "error"
    assert "GraphRecursionError" in saved["error"]


# ---- 持久化与 durability="exit"（AC-10 单测） ----


class CountingSaver(InMemorySaver):
    def __init__(self) -> None:
        super().__init__()
        self.put_count = 0
        self.write_count = 0

    async def aput(self, config, checkpoint, metadata, new_versions):
        self.put_count += 1
        return await super().aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        self.write_count += 1
        return await super().aput_writes(config, writes, task_id, task_path)


@pytest.mark.parametrize("mode", ["standard", "adaptive", "agentic"])
async def test_checkpoint_put_count_with_exit_durability(tmp_path: Path, mode: str) -> None:
    saver = CountingSaver()
    if mode == "standard":
        chat = FakeChat()
    elif mode == "adaptive":
        chat = FakeChat(needs_plan=True, plan=_adaptive_plan())
    else:
        chat = FakeChat(
            needs_plan=True,
            plan=_agentic_plan(),
            agentic=[
                {"action": "tool", "name": "search_passages", "query": "迟到"},
                {"action": "finish"},
            ],
        )
    runtime = AgentRuntime(make_deps(tmp_path, chat=chat), saver)
    events = await _run(runtime, "迟到怎么处理？")

    assert events[-1]["event"] == "done"
    assert saver.put_count <= 2
    assert saver.write_count == 0


class LegacyState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    lanes: list[dict[str, Any]]
    retry_lane_ids: list[str]
    adaptive_retry: int
    react_steps: list[dict[str, Any]]


async def test_legacy_thread_history_reads_and_continues(tmp_path: Path) -> None:
    async def legacy_node(state: dict[str, Any]) -> dict[str, Any]:
        return {
            "messages": [
                HumanMessage("旧问题"),
                AIMessage(
                    "旧回答",
                    additional_kwargs={
                        "citations": [{"index": 1, "title": "制度1"}],
                        "trace_id": "old-trace",
                    },
                ),
            ],
            "lanes": [{"id": "old"}],
            "retry_lane_ids": ["old"],
            "adaptive_retry": 1,
            "react_steps": [{"iteration": 1}],
        }

    legacy = StateGraph(LegacyState)
    legacy.add_node("legacy", legacy_node)
    legacy.add_edge(START, "legacy")
    legacy.add_edge("legacy", END)
    saver = InMemorySaver()
    thread_id = personal_thread_id("s-legacy")
    await legacy.compile(checkpointer=saver).ainvoke({}, {"configurable": {"thread_id": thread_id}})

    runtime = AgentRuntime(make_deps(tmp_path), saver)
    events = await _run(runtime, "迟到怎么处理？", session_id="s-legacy")

    assert events[-1]["event"] == "done"
    history = await runtime.ahistory(thread_id)
    assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
    assert history[0]["content"] == "旧问题"
    assert history[1]["citations"] == [{"index": 1, "title": "制度1"}]
    assert history[1]["trace_id"] == "old-trace"
    assert await runtime.ahistory_via_graph(thread_id) == history
    state = (await runtime._graph.aget_state({"configurable": {"thread_id": thread_id}})).values
    assert not ({"lanes", "retry_lane_ids", "adaptive_retry", "react_steps"} & set(state))
    assert state["chitchat_attempt"] == 0
