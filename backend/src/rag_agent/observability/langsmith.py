"""LangSmith 追踪（可选，默认关闭）。

- LangGraph 的图与节点在开启追踪后会自动上报；这里补三件事：
  1. 把 backend/.env 里的 LANGSMITH_* 导出到进程环境（langsmith 只读环境变量，.env 不会自动生效）；
  2. 模型调用走的是 LiteLLM，不是 LangChain，所以用 traceable 把聊天与重排包成嵌套在图运行里的
     子运行，能看到每次模型调用的输入、输出、耗时与 token 用量；
  3. 进程退出前把缓冲里的运行刷出去。
- 开启后，问题、检索到的原文与答案会发往 LangSmith（LANGSMITH_ENDPOINT 可指向私有部署，
  LANGSMITH_HIDE_INPUTS / LANGSMITH_HIDE_OUTPUTS=true 可以隐藏内容、只留结构与耗时）。
- 追踪失败只会在日志里告警，不影响问答。
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import aclosing
from typing import Any

from dotenv import dotenv_values
from langsmith import traceable
from langsmith.run_trees import get_cached_client

from rag_agent.config.settings import resolve_env_file
from rag_agent.model_gateway.chat import AsyncChatStream
from rag_agent.models.schemas import ChatMessage, ChatResult, RerankHit, Usage

logger = logging.getLogger(__name__)

ENV_NAMES = (
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "LANGSMITH_PROJECT",
    "LANGSMITH_ENDPOINT",
    "LANGSMITH_WORKSPACE_ID",
    "LANGSMITH_HIDE_INPUTS",
    "LANGSMITH_HIDE_OUTPUTS",
)
DEFAULT_PROJECT = "nexa-agent"
_TRUE = {"1", "true", "yes", "on"}


def configure_langsmith() -> bool:
    """按 .env / 环境变量决定是否开启追踪，返回是否开启。必须在第一次产生运行之前调用。

    已在进程环境里的变量优先，不会被 .env 覆盖。开了追踪却没有 API key 时直接关掉并告警，
    避免每次运行都上报失败。
    """
    env_file = resolve_env_file()
    values = dotenv_values(env_file) if env_file else {}
    for name in ENV_NAMES:
        if name not in os.environ and values.get(name):
            os.environ[name] = str(values[name])
    if os.environ.get("LANGSMITH_TRACING", "").strip().lower() not in _TRUE:
        return False
    if not os.environ.get("LANGSMITH_API_KEY", "").strip():
        logger.warning("LANGSMITH_TRACING 已开启但没有 LANGSMITH_API_KEY，已关闭 LangSmith 追踪。")
        os.environ["LANGSMITH_TRACING"] = "false"
        return False
    os.environ.setdefault("LANGSMITH_PROJECT", DEFAULT_PROJECT)
    logger.info("LangSmith 追踪已开启，项目：%s", os.environ["LANGSMITH_PROJECT"])
    return True


def flush_langsmith() -> None:
    """把缓冲里还没上报的运行发出去（进程退出前调用）。"""
    try:
        get_cached_client().flush()
    except Exception:
        logger.warning("LangSmith 刷新失败", exc_info=True)


# ---- 模型调用的子运行 ----


def _dump_messages(messages: Sequence[ChatMessage]) -> list[dict[str, str]]:
    return [{"role": m.role, "content": m.content} for m in messages]


def _chat_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    return {**inputs, "messages": _dump_messages(inputs["messages"])}


def _stream_inputs(inputs: dict[str, Any]) -> dict[str, Any]:
    visible = {k: v for k, v in inputs.items() if k != "inner_stream"}
    return {**visible, "messages": _dump_messages(visible["messages"])}


def _chat_outputs(result: ChatResult | None) -> dict[str, Any]:
    if result is None:  # 调用抛异常时 langsmith 也会走到这里
        return {}
    usage = result.usage
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": result.text},
                "finish_reason": result.finish_reason,
            }
        ],
        "model": result.model,
        "usage_metadata": {
            "input_tokens": usage.prompt_tokens,
            "output_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens,
        },
    }


def _stream_outputs(chunks: Sequence[str]) -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": "".join(chunks)}}],
    }


def _rerank_outputs(hits: list[RerankHit] | None) -> dict[str, Any]:
    if hits is None:
        return {}
    return {"hits": [{"index": h.index, "score": h.score} for h in hits]}


class TracedChat:
    """ChatClient 的包装：每次调用在 LangSmith 里是一个 llm 子运行。"""

    def __init__(self, inner: Any, model: str) -> None:
        self._inner = inner
        meta = {"ls_provider": "litellm", "ls_model_name": model}

        @traceable(
            run_type="llm",
            name="chat.complete",
            metadata=meta,
            process_inputs=_chat_inputs,
            process_outputs=_chat_outputs,
        )
        def complete(
            messages: list[ChatMessage],
            temperature: float | None = None,
            max_tokens: int | None = None,
            timeout: float | None = None,
        ) -> ChatResult:
            return inner.complete(
                messages, temperature=temperature, max_tokens=max_tokens, timeout=timeout
            )

        @traceable(
            run_type="llm",
            name="chat.stream",
            metadata=meta,
            process_inputs=_stream_inputs,
            reduce_fn=_stream_outputs,
        )
        def stream(
            inner_stream: Any,
            messages: list[ChatMessage],
            temperature: float | None = None,
            max_tokens: int | None = None,
        ) -> Iterator[str]:
            yield from inner_stream

        @traceable(
            run_type="llm",
            name="chat.acomplete",
            metadata=meta,
            process_inputs=_chat_inputs,
            process_outputs=_chat_outputs,
        )
        async def acomplete(
            messages: list[ChatMessage],
            temperature: float | None = None,
            max_tokens: int | None = None,
            timeout: float | None = None,
        ) -> ChatResult:
            return await inner.acomplete(
                messages, temperature=temperature, max_tokens=max_tokens, timeout=timeout
            )

        self._meta = meta
        self._acomplete = acomplete
        self._complete = complete
        self._stream = stream

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        return self._complete(messages, temperature, max_tokens, timeout)

    def stream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Any:
        inner_stream = self._inner.stream(messages, temperature=temperature, max_tokens=max_tokens)
        return _TracedChatStream(self._stream, inner_stream, messages, temperature, max_tokens)

    async def acomplete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        return await self._acomplete(messages, temperature, max_tokens, timeout)

    def astream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncChatStream:
        inner_stream = self._inner.astream(messages, temperature=temperature, max_tokens=max_tokens)

        def outputs(chunks: Sequence[str]) -> dict[str, Any]:
            return _chat_outputs(
                ChatResult(text="".join(chunks), model=inner_stream.model, usage=inner_stream.usage)
            )

        @traceable(
            run_type="llm",
            name="chat.astream",
            metadata=self._meta,
            process_inputs=_stream_inputs,
            reduce_fn=outputs,
        )
        async def stream(
            inner_stream: AsyncIterator[str],
            messages: list[ChatMessage],
            temperature: float | None,
            max_tokens: int | None,
        ) -> AsyncIterator[str]:
            async for delta in inner_stream:
                yield delta

        return _AsyncTracedChatStream(stream, inner_stream, messages, temperature, max_tokens)

    def __getattr__(self, name: str) -> Any:  # 其余属性（如 logical_model）透传
        return getattr(self._inner, name)


class _TracedStream:
    """包一层流式调用：迭代时写入 LangSmith，读完后透传内部流的用量。"""

    def __init__(
        self,
        traced_stream: Any,
        inner: Any,
        messages: list[ChatMessage],
        temperature: float | None,
        max_tokens: int | None,
    ) -> None:
        self._traced_stream = traced_stream
        self._inner = inner
        self._messages = messages
        self._temperature = temperature
        self._max_tokens = max_tokens

    @property
    def usage(self) -> Usage:
        return self._inner.usage

    @property
    def model(self) -> str:
        return str(self._inner.model)

    @property
    def estimated(self) -> bool:
        return bool(getattr(self._inner, "estimated", False))


class _TracedChatStream(_TracedStream):
    def __iter__(self) -> Iterator[str]:
        yield from self._traced_stream(
            self._inner, self._messages, self._temperature, self._max_tokens
        )


class _AsyncTracedChatStream(_TracedStream):
    async def __aiter__(self) -> AsyncIterator[str]:
        inner_iterator = aiter(self._inner)
        try:
            traced = self._traced_stream(
                inner_iterator, self._messages, self._temperature, self._max_tokens
            )
            async with aclosing(traced):
                async for delta in traced:
                    yield delta
        finally:
            # LangSmith 在追踪流提前关闭时不会关闭传入的迭代器。
            close = getattr(inner_iterator, "aclose", None)
            if close is not None:
                await close()


class TracedReranker:
    """RerankClient 的包装：每次调用在 LangSmith 里是一个 tool 子运行。"""

    def __init__(self, inner: Any, model: str) -> None:
        self._inner = inner

        @traceable(
            run_type="tool",
            name="rerank",
            metadata={"ls_provider": "litellm", "ls_model_name": model},
            process_outputs=_rerank_outputs,
        )
        def rerank(query: str, documents: list[str], top_n: int | None = None) -> list[RerankHit]:
            return inner.rerank(query, documents, top_n=top_n)

        @traceable(
            run_type="tool",
            name="rerank",
            metadata={"ls_provider": "litellm", "ls_model_name": model},
            process_outputs=_rerank_outputs,
        )
        async def arerank(
            query: str, documents: list[str], top_n: int | None = None
        ) -> list[RerankHit]:
            return await inner.arerank(query, documents, top_n=top_n)

        self._arerank = arerank
        self._rerank = rerank

    def rerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[RerankHit]:
        return self._rerank(query, documents, top_n)

    async def arerank(
        self, query: str, documents: list[str], top_n: int | None = None
    ) -> list[RerankHit]:
        return await self._arerank(query, documents, top_n)
