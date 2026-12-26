"""LangSmith 集成：环境导出与开关逻辑，以及模型调用包装成子运行（用记录型 client，不联网）。"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import aclosing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langsmith import Client, traceable
from langsmith.run_helpers import tracing_context
from tests.support.fake_agent import FakeChat, FakeReranker, make_deps

from rag_agent.agent.graphs.rag_qa import build_rag_graph
from rag_agent.agent.runtime import _with_traced_models
from rag_agent.model_gateway.exceptions import ModelRequestError
from rag_agent.models.schemas import ChatMessage, ChatResult, RerankHit, Usage
from rag_agent.observability.langsmith import (
    ENV_NAMES,
    TracedChat,
    TracedReranker,
    configure_langsmith,
)
from rag_agent.rag.generation.prompts import CLASSIFY_SYSTEM


@pytest.fixture(autouse=True)
def isolated_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    """configure_langsmith 会写 os.environ；换成副本，测试结束自动还原。"""
    env = {k: v for k, v in os.environ.items() if k not in ENV_NAMES}
    monkeypatch.setattr(os, "environ", env)


def _env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("RAG_ENV_FILE", str(path))


def test_disabled_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env_file(tmp_path, monkeypatch, "LANGSMITH_API_KEY=lsv2_x\n")
    assert configure_langsmith() is False
    assert os.environ["LANGSMITH_API_KEY"] == "lsv2_x"  # .env 的值仍会导出，供之后开启时使用


def test_enabled_from_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env_file(tmp_path, monkeypatch, "LANGSMITH_TRACING=true\nLANGSMITH_API_KEY=lsv2_x\n")
    assert configure_langsmith() is True
    assert os.environ["LANGSMITH_PROJECT"] == "nexa-agent"  # 默认项目名


def test_process_env_wins_over_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _env_file(
        tmp_path,
        monkeypatch,
        "LANGSMITH_TRACING=true\nLANGSMITH_API_KEY=from_file\nLANGSMITH_PROJECT=file-project\n",
    )
    monkeypatch.setenv("LANGSMITH_PROJECT", "env-project")
    assert configure_langsmith() is True
    assert os.environ["LANGSMITH_PROJECT"] == "env-project"
    assert os.environ["LANGSMITH_API_KEY"] == "from_file"


def test_tracing_without_api_key_is_switched_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _env_file(tmp_path, monkeypatch, "LANGSMITH_TRACING=true\n")
    assert configure_langsmith() is False
    assert os.environ["LANGSMITH_TRACING"] == "false"
    assert "LANGSMITH_API_KEY" in caplog.text


# ---- 子运行 ----


class RecordingClient(Client):
    """只记录运行，不联网。"""

    def __init__(self) -> None:
        super().__init__(api_key="test", api_url="http://localhost:1", auto_batch_tracing=False)
        self.created: list[dict[str, Any]] = []
        self.updated: list[dict[str, Any]] = []

    def create_run(self, name: str, inputs: dict[str, Any], run_type: str, **kwargs: Any) -> None:
        self.created.append({"name": name, "inputs": inputs, "run_type": run_type, **kwargs})

    def update_run(self, run_id: Any, **kwargs: Any) -> None:
        self.updated.append({"id": str(run_id), **kwargs})


def _run(client: RecordingClient, fn: Any, *args: Any, **kwargs: Any) -> Any:
    @traceable(name="parent", run_type="chain")
    def parent() -> Any:
        return fn(*args, **kwargs)

    with tracing_context(enabled=True, client=client):
        return parent()


def _by_name(client: RecordingClient, name: str) -> dict[str, Any]:
    return next(r for r in client.created if r["name"] == name)


def _update_of(client: RecordingClient, run: dict[str, Any]) -> dict[str, Any]:
    return next(u for u in client.updated if u["id"] == str(run["id"]))


def test_chat_complete_is_a_nested_llm_run() -> None:
    client = RecordingClient()
    chat = TracedChat(FakeChat(intent="knowledge_qa"), "chat-default")
    messages = [ChatMessage("system", CLASSIFY_SYSTEM), ChatMessage("user", "你好")]
    result = _run(client, chat.complete, messages, temperature=0.2)
    assert result.text  # 返回值原样透传

    run = _by_name(client, "chat.complete")
    assert run["run_type"] == "llm"
    assert run["parent_run_id"] == _by_name(client, "parent")["id"]
    assert run["inputs"]["messages"][-1] == {"role": "user", "content": "你好"}
    assert run["extra"]["metadata"]["ls_model_name"] == "chat-default"
    outputs = _update_of(client, run)["outputs"]
    assert outputs["choices"][0]["message"]["content"] == result.text
    assert set(outputs["usage_metadata"]) == {"input_tokens", "output_tokens", "total_tokens"}


def test_chat_stream_records_joined_text_and_yields_every_chunk() -> None:
    client = RecordingClient()
    chat = TracedChat(FakeChat(answers=["第一段，第二段 [1]"]), "chat-default")

    def consume() -> list[str]:
        return list(chat.stream([ChatMessage("user", "问")], temperature=0.1))

    chunks = _run(client, consume)
    assert "".join(chunks) == "第一段，第二段 [1]"
    outputs = _update_of(client, _by_name(client, "chat.stream"))["outputs"]
    assert outputs["choices"][0]["message"]["content"] == "第一段，第二段 [1]"


def test_chat_error_is_recorded_reraised_and_not_noisy(caplog: pytest.LogCaptureFixture) -> None:
    client = RecordingClient()
    chat = TracedChat(FakeChat(classify_error=RuntimeError("boom")), "chat-default")
    with pytest.raises(RuntimeError, match="boom"):
        _run(client, chat.complete, [ChatMessage("system", CLASSIFY_SYSTEM)])
    assert "boom" in _update_of(client, _by_name(client, "chat.complete"))["error"]
    assert "process_outputs failed" not in caplog.text


async def test_reranker_is_a_tool_run() -> None:
    client = RecordingClient()
    reranker = TracedReranker(FakeReranker(order=[1, 0]), "rerank-qwen3")
    with tracing_context(enabled=True, client=client):
        hits = await reranker.arerank("问题", ["a", "b"], 2)
    assert [h.index for h in hits] == [1, 0]
    run = _by_name(client, "rerank")
    assert run["run_type"] == "tool"
    assert [h["index"] for h in _update_of(client, run)["outputs"]["hits"]] == [1, 0]


def test_wrapper_forwards_unknown_attributes() -> None:
    inner = FakeChat()
    inner.logical_model = "chat-default"  # type: ignore[attr-defined]
    assert TracedChat(inner, "x").logical_model == "chat-default"


def test_traced_chat_forwards_optional_timeout() -> None:
    inner = FakeChat()
    chat = TracedChat(inner, "chat-default")
    chat.complete([ChatMessage("system", CLASSIFY_SYSTEM)], timeout=1.5)
    assert inner.complete_timeouts == [1.5]
    chat.complete([ChatMessage("system", CLASSIFY_SYSTEM)])
    assert inner.complete_timeouts == [1.5, None]


def test_with_traced_models_wraps_judge_chat(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, chat=FakeChat(), judge_chat=FakeChat())
    wrapped = _with_traced_models(deps)
    assert isinstance(wrapped.chat, TracedChat)
    assert isinstance(wrapped.judge_chat, TracedChat)
    assert wrapped.judge_chat is not deps.judge_chat
    assert wrapped.rewrite_chat is None


def test_with_traced_models_wraps_once(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, reranker=FakeReranker())
    wrapped = _with_traced_models(deps)
    assert isinstance(wrapped.chat, TracedChat)
    assert isinstance(wrapped.reranker, TracedReranker)
    again = _with_traced_models(wrapped)
    assert again.chat is wrapped.chat and again.reranker is wrapped.reranker
    assert deps.chat is not wrapped.chat  # 原 deps 不被修改


def test_with_traced_models_wraps_dedicated_rewrite_model(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, rewrite_chat=FakeChat(), rewrite_model="rewrite-fast")
    wrapped = _with_traced_models(deps)
    assert isinstance(wrapped.rewrite_chat, TracedChat)
    assert wrapped.rewrite_chat is not wrapped.chat


def test_with_traced_models_without_reranker(tmp_path: Path) -> None:
    assert _with_traced_models(make_deps(tmp_path)).reranker is None


async def test_graph_still_answers_with_traced_models(tmp_path: Path) -> None:
    """包装后的 chat / reranker 跑完整张图，答案不变，且产生嵌套在节点下的 llm 子运行。"""
    deps = _with_traced_models(make_deps(tmp_path, reranker=FakeReranker(), agent_rerank=True))
    graph = build_rag_graph(InMemorySaver())
    client = RecordingClient()
    with tracing_context(enabled=True, client=client):
        state = await graph.ainvoke(
            {"question": "迟到怎么处理", "request_id": "r", "session_id": "s", "user_id": "u"},
            {"configurable": {"thread_id": "s"}},
            context=deps,
        )
    assert state["response"]["answer"]
    names = {r["name"] for r in client.created}
    assert {"chat.acomplete", "chat.astream", "rerank"} <= names
    child_runs = [r for r in client.created if r["name"] in {"chat.acomplete", "chat.astream"}]
    assert all(r.get("parent_run_id") for r in child_runs)  # 都挂在图里的节点下


async def test_async_model_calls_are_nested_runs_and_forward_results() -> None:
    class Stream:
        usage = Usage()
        model = "pending"
        estimated = False

        async def __aiter__(self) -> AsyncIterator[str]:
            yield "第一段"
            yield "第二段"
            self.usage = Usage(20, 8, 28)
            self.model = "actual"
            self.estimated = True

    client = RecordingClient()
    messages = [ChatMessage("user", "问")]
    completion = ChatResult("答案", "actual", Usage(2, 3, 5))
    acomplete = AsyncMock(return_value=completion)
    astream = Mock(return_value=Stream())
    chat = TracedChat(SimpleNamespace(acomplete=acomplete, astream=astream), "chat-default")
    ranked = [RerankHit(index=1, score=0.9)]
    arerank = AsyncMock(return_value=ranked)
    reranker = TracedReranker(SimpleNamespace(arerank=arerank), "rerank-default")

    @traceable(name="parent", run_type="chain")
    async def parent() -> None:
        result = await chat.acomplete(messages, temperature=0, max_tokens=12, timeout=1)
        assert result is completion
        stream = chat.astream(messages, temperature=0.2, max_tokens=10)
        assert [delta async for delta in stream] == ["第一段", "第二段"]
        assert stream.usage == Usage(20, 8, 28)
        assert stream.model == "actual"
        assert stream.estimated
        assert await reranker.arerank("问题", ["a", "b"], 1) is ranked

    with tracing_context(enabled=True, client=client):
        await parent()

    acomplete.assert_awaited_once_with(messages, temperature=0, max_tokens=12, timeout=1)
    astream.assert_called_once_with(messages, temperature=0.2, max_tokens=10)
    arerank.assert_awaited_once_with("问题", ["a", "b"], top_n=1)
    parent_id = _by_name(client, "parent")["id"]
    for name, run_type in [("chat.acomplete", "llm"), ("chat.astream", "llm"), ("rerank", "tool")]:
        run = _by_name(client, name)
        assert run["run_type"] == run_type
        assert run["parent_run_id"] == parent_id
        if run_type == "llm":
            assert run["inputs"]["messages"] == [{"role": "user", "content": "问"}]
            assert "inner_stream" not in run["inputs"]

    complete_outputs = _update_of(client, _by_name(client, "chat.acomplete"))["outputs"]
    assert complete_outputs["usage_metadata"]["total_tokens"] == 5
    stream_outputs = _update_of(client, _by_name(client, "chat.astream"))["outputs"]
    assert stream_outputs["choices"][0]["message"]["content"] == "第一段第二段"
    assert stream_outputs["model"] == "actual"
    assert stream_outputs["usage_metadata"] == {
        "input_tokens": 20,
        "output_tokens": 8,
        "total_tokens": 28,
    }
    assert _update_of(client, _by_name(client, "rerank"))["outputs"] == {
        "hits": [{"index": 1, "score": 0.9}]
    }


async def test_traced_astream_closes_inner_iterator_on_early_exit() -> None:
    closed = False

    class Stream:
        async def __aiter__(self) -> AsyncIterator[str]:
            nonlocal closed
            try:
                yield "第一段"
                yield "第二段"
            finally:
                closed = True

        model = "chat"
        usage = Usage()
        estimated = False

    client = RecordingClient()
    chat = TracedChat(SimpleNamespace(astream=Mock(return_value=Stream())), "chat")
    with tracing_context(enabled=True, client=client):
        async with aclosing(aiter(chat.astream([ChatMessage("user", "问")]))) as iterator:
            assert await anext(iterator) == "第一段"
        assert closed
    assert _update_of(client, _by_name(client, "chat.astream"))["outputs"]["choices"]


@pytest.mark.parametrize("cancel", [False, True])
async def test_traced_astream_preserves_failure_when_inner_close_fails(cancel: bool) -> None:
    started = asyncio.Event()
    failure = ModelRequestError("model request failed")

    class Stream:
        model = "chat"
        usage = Usage()

        def __aiter__(self):
            return self

        async def __anext__(self):
            started.set()
            if cancel:
                await asyncio.Future()
            raise failure

        aclose = AsyncMock(side_effect=OSError("inner cleanup failed"))

    client = RecordingClient()
    stream = Stream()
    chat = TracedChat(SimpleNamespace(astream=Mock(return_value=stream)), "chat")
    with tracing_context(enabled=True, client=client):
        iterator = aiter(chat.astream([ChatMessage("user", "问")]))
        if cancel:
            task = asyncio.create_task(anext(iterator))
            await asyncio.wait_for(started.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.cancelled()
        else:
            with pytest.raises(ModelRequestError) as caught:
                await anext(iterator)
            assert caught.value is failure

    stream.aclose.assert_awaited_once()
    assert _update_of(client, _by_name(client, "chat.astream"))["error"]
