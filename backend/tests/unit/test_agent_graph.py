"""LangGraph 流程：用替身跑通 15 个节点、各条分支、降级和多轮对话（内存 checkpointer）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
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

from rag_agent.agent.runtime import AgentRuntime
from rag_agent.rag.generation.prompts import (
    NO_EVIDENCE_REPLY,
    OUT_OF_SCOPE_REPLY,
    REWRITE_SYSTEM,
)

FULL_PATH = [
    "initialize",
    "classify_intent",
    "rewrite_query",
    "plan_query",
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


def _run(runtime: AgentRuntime, question: str, **kwargs: Any) -> list[dict[str, Any]]:
    return list(runtime.stream_chat(question, **kwargs))


def _nodes(events: list[dict[str, Any]]) -> list[str]:
    return [e["data"]["node"] for e in events if e["event"] == "node"]


def _tokens(events: list[dict[str, Any]]) -> str:
    return "".join(e["data"]["text"] for e in events if e["event"] == "token")


def _done(events: list[dict[str, Any]]) -> dict[str, Any]:
    assert events[-1]["event"] == "done", events[-1]
    return events[-1]["data"]


# ---- 主流程 ----


def test_full_path_for_knowledge_question(tmp_path: Path) -> None:
    traces = FakeTraces()
    chat = FakeChat()
    runtime = _runtime(tmp_path, chat=chat, traces=traces)
    events = _run(runtime, "迟到怎么处理？", session_id="s-full")

    assert events[0]["event"] == "meta" and events[0]["data"]["session_id"] == "s-full"
    assert sorted(_nodes(events)) == sorted(FULL_PATH)  # 并行的两路顺序不固定
    assert _nodes(events)[:4] == FULL_PATH[:4] and _nodes(events)[-8:] == FULL_PATH[-8:]

    done = _done(events)
    response = done["response"]
    assert _tokens(events) == response["answer"] == "迟到超过30分钟按旷工半天处理 [1]。"
    assert [c["index"] for c in response["citations"]] == [1]
    assert response["citations"][0]["title"] == "制度1"
    assert response["contexts"] and "旷工" in response["contexts"][0]
    assert response["intent"] == "knowledge_qa" and response["evidence_sufficient"]
    assert response["validation"]["passed"] and response["degraded"] == []
    assert response["rewritten_query"] == "迟到怎么处理？"

    # 首轮没有历史，不调用改写模型；只有分类 1 次 + 作答 1 次
    assert len(chat.complete_calls) == 1 and len(chat.stream_calls) == 1
    # 轨迹落库：状态、各节点记录齐全
    saved = traces.saved[0]
    assert saved["trace_id"] == done["trace_id"] and saved["status"] == "ok"
    assert {s["node"] for s in saved["steps"]} == set(FULL_PATH[:-1])
    # 参考资料进了提示词
    assert (
        "参考资料" in chat.stream_calls[0][0].content
        and "[1] 《制度1》" in chat.stream_calls[0][0].content
    )


def test_hybrid_fuses_both_routes(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    events = _run(runtime, "迟到怎么处理？")
    fusion = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "fusion"
    )
    assert fusion["summary"]["fused"] == 3  # doc1（两路）+ doc2（向量）+ doc3（BM25）
    # 轨迹同时记录节点收到的输入：两路候选各自的命中数
    assert fusion["input"]["vector_hits"] == 2
    assert fusion["input"]["keyword_hits"] == 2


def test_every_node_records_its_input(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    events = _run(runtime, "迟到怎么处理？")
    nodes = [e["data"] for e in events if e["event"] == "node"]
    assert nodes and all(isinstance(n["input"], dict) for n in nodes)
    initialize = next(n for n in nodes if n["node"] == "initialize")
    assert initialize["input"]["question"] == "迟到怎么处理？"
    classify = next(n for n in nodes if n["node"] == "classify_intent")
    generate = next(n for n in nodes if n["node"] == "generate_answer")
    assert classify["usage"]["total_tokens"] == 16 and generate["usage"]["total_tokens"] == 28
    assert "usage" not in initialize


# ---- 分支 ----


def test_chitchat_skips_retrieval_and_classification_model(tmp_path: Path) -> None:
    chat = FakeChat(answers=["你好，我是制度助手。"])
    events = _run(_runtime(tmp_path, chat=chat), "你好")
    assert _nodes(events) == [
        "initialize",
        "classify_intent",
        "generate_answer",
        "validate_answer",
        "quality_gate",
        "format_response",
        "persist_trace",
    ]
    assert chat.complete_calls == []  # 寒暄走规则，不调用分类模型
    assert _done(events)["response"]["intent"] == "chitchat"


def test_out_of_scope_gets_fixed_reply_without_model_call(tmp_path: Path) -> None:
    chat = FakeChat(intent="out_of_scope")
    events = _run(_runtime(tmp_path, chat=chat), "红烧肉怎么做")
    assert _done(events)["response"]["answer"] == OUT_OF_SCOPE_REPLY
    assert chat.stream_calls == [] and "dense_retrieval" not in _nodes(events)


def test_insufficient_evidence_refuses_without_generation(tmp_path: Path) -> None:
    weak = FakeSearch(dense=[make_hit(1, vector=0.4)], sparse=[])
    chat = FakeChat()
    events = _run(_runtime(tmp_path, chat=chat, search=weak), "今天天气怎么样")
    response = _done(events)["response"]
    assert response["answer"] == NO_EVIDENCE_REPLY
    assert response["evidence_sufficient"] is False and response["citations"] == []
    assert response["contexts"] == []
    assert response["validation"]["passed"]
    assert chat.stream_calls == []  # 没有依据就不让模型自由发挥


def test_threshold_is_configurable(tmp_path: Path) -> None:
    mid = FakeSearch(dense=[make_hit(1, vector=0.5)], sparse=[])
    strict = _done(_run(_runtime(tmp_path, search=mid), "迟到怎么处理？"))["response"]
    lenient = _done(
        _run(_runtime(tmp_path, search=mid, agent_evidence_threshold=0.4), "迟到怎么处理？")
    )["response"]
    assert strict["evidence_sufficient"] is False and lenient["evidence_sufficient"] is True


def test_insufficient_evidence_retries_once_with_original_question(tmp_path: Path) -> None:
    weak = FakeSearch(dense=[make_hit(1, vector=0.3)], sparse=[])
    chat = FakeChat(rewrite="迟到的处理规定")
    runtime = _runtime(tmp_path, chat=chat, search=weak)
    _run(runtime, "迟到怎么处理？", session_id="s-retry")  # 第一轮：建立历史（无历史不改写）
    weak.queries.clear()
    events = _run(runtime, "那早退呢", session_id="s-retry")
    nodes = _nodes(events)
    assert nodes.count("plan_query") == 2 and nodes.count("evaluate_retrieval") == 2
    dense_queries = [q for kind, q, _ in weak.queries if kind == "dense"]
    assert dense_queries == ["迟到的处理规定", "那早退呢"]  # 重试换回原问题
    top_ks = [k for kind, _, k in weak.queries if kind == "dense"]
    assert top_ks[1] > top_ks[0]  # 放宽候选数量


def test_category_filter_restricts_results(tmp_path: Path) -> None:
    docs = FakeDocs({"人事": ["doc2"]})
    events = _run(_runtime(tmp_path, docs=docs), "迟到怎么处理？", category="人事")
    response = _done(events)["response"]
    # 只剩 doc2（向量路里相似度 0.7），仍高于阈值，引用只可能是它
    assert response["evidence_sufficient"]
    assert [c["title"] for c in response["citations"]] == ["制度2"]
    fused = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "fusion"
    )
    assert fused["summary"]["fused"] == 1
    plan = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "plan_query"
    )
    assert plan["summary"]["filtered"] is True


# ---- 辅助调用（分类 / 改写）----


def _node(events: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return next(e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == name)


def test_rewrite_runs_with_history_and_uses_the_rewritten_query(tmp_path: Path) -> None:
    search = FakeSearch()
    runtime = _runtime(tmp_path, chat=FakeChat(rewrite="早退的处理规定"), search=search)
    _run(runtime, "迟到怎么处理？", session_id="s-rw")
    first = _node(_run(runtime, "那早退呢", session_id="s-rw"), "rewrite_query")
    assert first["status"] == "ok" and first["summary"]["rewritten_query"] == "早退的处理规定"
    assert [q for kind, q, _ in search.queries if kind == "dense"][-1] == "早退的处理规定"


def test_empty_rewrite_is_reported_as_degraded_not_ok(tmp_path: Path) -> None:
    """思考型模型额度不够时正文为空：要退回原问题，并且在轨迹里如实标成 degraded。"""
    runtime = _runtime(tmp_path, chat=FakeChat(rewrite=""))
    _run(runtime, "迟到怎么处理？", session_id="s-empty")
    step = _node(_run(runtime, "那早退呢", session_id="s-empty"), "rewrite_query")
    assert step["status"] == "degraded" and "改写结果为空" in step["reason"]
    assert step["summary"]["rewritten_query"] == "那早退呢"


def test_aux_calls_leave_room_for_thinking_models(tmp_path: Path) -> None:
    """分类、改写的 max_tokens 不能太小：思考型模型会先用掉额度写思考，正文会变成空。"""
    chat = FakeChat(rewrite="迟到的规定")
    runtime = _runtime(tmp_path, chat=chat)
    _run(runtime, "迟到怎么处理？", session_id="s-budget")
    _run(runtime, "那早退呢", session_id="s-budget")  # 第二轮才会调改写
    assert len(chat.complete_max_tokens) >= 3  # 分类 + 分类 + 改写
    assert all(n is not None and n >= 512 for n in chat.complete_max_tokens)


def test_rewrite_can_use_a_dedicated_model(tmp_path: Path) -> None:
    main = FakeChat(rewrite="不该用到的改写")
    rewriter = FakeChat(rewrite="早退的处理规定")
    runtime = _runtime(tmp_path, chat=main, rewrite_chat=rewriter)
    _run(runtime, "迟到怎么处理？", session_id="s-dedicated")
    step = _node(_run(runtime, "那早退呢", session_id="s-dedicated"), "rewrite_query")
    assert step["summary"]["rewritten_query"] == "早退的处理规定"
    assert len(rewriter.complete_calls) == 1  # 只有改写走专用模型
    assert all(call[0].content != REWRITE_SYSTEM for call in main.complete_calls)
    assert main.stream_calls and not rewriter.stream_calls  # 分类与作答仍用主模型


# ---- 重排 ----


def test_rerank_reorders_when_enabled(tmp_path: Path) -> None:
    reranker = FakeReranker(order=[2, 0, 1])
    chat = FakeChat(answers=["见 [1]。"])
    runtime = _runtime(tmp_path, chat=chat, reranker=reranker, agent_rerank=True)
    events = _run(runtime, "迟到怎么处理？")
    rerank = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "rerank"
    )
    assert rerank["summary"]["reranked"] is True and reranker.calls[0][2] == 5
    # 重排把融合结果里下标 2 的块排在最前，它就是上下文里的 [1]
    first_context_line = chat.stream_calls[0][0].content.split("[1] ")[1].splitlines()[0]
    assert first_context_line.startswith("《制度")
    assert _done(events)["response"]["citations"][0]["index"] == 1


def test_rerank_failure_degrades_to_fusion_order(tmp_path: Path) -> None:
    reranker = FakeReranker(error=unavailable())
    runtime = _runtime(tmp_path, reranker=reranker, agent_rerank=True)
    events = _run(runtime, "迟到怎么处理？")
    rerank = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "rerank"
    )
    assert rerank["status"] == "degraded" and "重排失败" in rerank["reason"]
    assert _done(events)["response"]["degraded"] == ["rerank"]


def test_rerank_is_off_by_default(tmp_path: Path) -> None:
    reranker = FakeReranker()
    _run(_runtime(tmp_path, reranker=reranker), "迟到怎么处理？")
    assert reranker.calls == []


# ---- 质量门 ----


def test_validation_failure_regenerates_once_with_feedback(tmp_path: Path) -> None:
    chat = FakeChat(answers=["按旷工处理。", "按旷工处理 [1]。"])
    events = _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")
    nodes = _nodes(events)
    assert nodes.count("generate_answer") == 2 and nodes.count("quality_gate") == 2
    assert any(e["event"] == "reset" for e in events)
    response = _done(events)["response"]
    assert response["answer"] == "按旷工处理 [1]。" and response["retry_count"] == 1
    assert "标注出处" in chat.stream_calls[1][0].content  # 校验意见带进了第二次提示词


def test_validation_failing_twice_falls_back_to_source_text(tmp_path: Path) -> None:
    chat = FakeChat(answers=["没有引用的回答。"])
    events = _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")
    response = _done(events)["response"]
    assert response["validation"]["fallback"] is True
    assert response["answer"].startswith("未能生成通过校验的回答")
    assert "迟到超过30分钟按旷工半天处理" in response["answer"]
    assert [c["index"] for c in response["citations"]] == [1, 2, 3]  # 兜底文本最多列 3 条
    # 前端最终看到的是兜底文本：最后一个 reset 之后的 token 拼起来就是答案
    last_reset = max(i for i, e in enumerate(events) if e["event"] == "reset")
    assert (
        "".join(e["data"]["text"] for e in events[last_reset:] if e["event"] == "token")
        == response["answer"]
    )


# ---- 降级与错误 ----


def test_classification_failure_degrades_to_knowledge_qa(tmp_path: Path) -> None:
    chat = FakeChat(classify_error=unavailable())
    events = _run(_runtime(tmp_path, chat=chat), "迟到怎么处理？")
    classify = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "classify_intent"
    )
    assert classify["status"] == "degraded"
    response = _done(events)["response"]
    assert response["intent"] == "knowledge_qa" and response["degraded"] == ["classify_intent"]


def test_generation_failure_emits_error_and_saves_failed_trace(tmp_path: Path) -> None:
    traces = FakeTraces()
    chat = FakeChat(stream_error=unavailable())
    events = _run(_runtime(tmp_path, chat=chat, traces=traces), "迟到怎么处理？")
    assert events[-1] == {
        "event": "error",
        "data": {"code": "model_unavailable", "message": "模型暂不可用"},
    }
    saved = traces.saved[0]
    assert saved["status"] == "error" and saved["error"].startswith("generate_answer:")
    assert [s["node"] for s in saved["steps"]][-1] == "assemble_context"


def test_unexpected_errors_do_not_leak_details(tmp_path: Path) -> None:
    class Boom(FakeSearch):
        def dense(self, query: str, top_k: int) -> list[dict[str, Any]]:
            raise RuntimeError("password=secret")

    events = _run(_runtime(tmp_path, search=Boom()), "迟到怎么处理？")
    assert events[-1]["data"] == {"code": "internal", "message": "服务内部错误，请稍后重试。"}


def test_trace_persistence_failure_does_not_break_the_answer(tmp_path: Path) -> None:
    events = _run(_runtime(tmp_path, traces=FakeTraces(fail=True)), "迟到怎么处理？")
    persist = events[-2]["data"]  # done 之前的最后一个节点事件
    assert persist["node"] == "persist_trace" and persist["status"] == "degraded"
    assert _done(events)["response"]["answer"]  # 用户照样拿到回答


# ---- 多轮对话 ----


def test_history_is_kept_per_session_and_used_for_rewriting(tmp_path: Path) -> None:
    chat = FakeChat(rewrite="加班的规定")
    runtime = _runtime(tmp_path, chat=chat)
    _run(runtime, "迟到怎么处理？", session_id="s-a")
    events = _run(runtime, "那加班呢", session_id="s-a")

    rewrite_call = chat.complete_calls[-1]
    roles = [m.role for m in rewrite_call]
    assert roles == ["system", "user", "assistant", "user"]
    assert rewrite_call[1].content == "迟到怎么处理？"
    plan = next(
        e["data"] for e in events if e["event"] == "node" and e["data"]["node"] == "plan_query"
    )
    assert plan["summary"]["query"] == "加班的规定"

    history = runtime.history("s-a")
    assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
    assert history[1]["citations"][0]["title"] == "制度1" and history[1]["trace_id"]
    # 另一个会话互不影响
    assert runtime.history("s-b") == []
    _run(runtime, "迟到怎么处理？", session_id="s-b")
    assert len(runtime.history("s-b")) == 2


def test_per_request_state_is_reset_between_turns(tmp_path: Path) -> None:
    chat = FakeChat(answers=["迟到按旷工处理 [1]。", "你好。"])
    runtime = _runtime(tmp_path, chat=chat)
    _run(runtime, "迟到怎么处理？", session_id="s-r")
    events = _run(runtime, "谢谢", session_id="s-r")  # 第二轮是寒暄：不应带着上一轮的引用
    response = _done(events)["response"]
    assert response["intent"] == "chitchat" and response["citations"] == []
    assert _tokens(events) == response["answer"] == "你好。"
    steps = [e["data"]["node"] for e in events if e["event"] == "node"]
    assert steps[0] == "initialize" and "dense_retrieval" not in steps


def test_empty_question_is_rejected(tmp_path: Path) -> None:
    events = _run(_runtime(tmp_path), "   ")
    assert events[-1]["event"] == "error" and events[-1]["data"]["code"] == "internal"


@pytest.mark.parametrize("session_id", [None, ""])
def test_session_id_is_generated_when_missing(tmp_path: Path, session_id: str | None) -> None:
    events = _run(_runtime(tmp_path), "你好", session_id=session_id)
    assert len(_done(events)["session_id"]) == 32
