"""Chat 模型：经 LiteLLM Router 调用 completion。"""

from __future__ import annotations

from asyncio import CancelledError
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

from rag_agent.model_gateway.exceptions import ModelResponseError, translate_litellm_error
from rag_agent.model_gateway.ledger import RunLedger, record_current_usage
from rag_agent.model_gateway.usage import finalize_usage_with_status, usage_from
from rag_agent.models.schemas import ChatMessage, ChatResult, Usage


class ChatStream(Protocol):
    """一次流式生成。迭代产出文本增量；读完后 usage / model / estimated 才是最终值。"""

    usage: Usage
    model: str
    estimated: bool

    def __iter__(self) -> Iterator[str]: ...


class AsyncChatStream(Protocol):
    """异步产出文本增量，完整消费后可读取最终用量。"""

    @property
    def usage(self) -> Usage: ...

    @property
    def model(self) -> str: ...

    @property
    def estimated(self) -> bool: ...

    @property
    def usage_status(self) -> str: ...

    @property
    def call_id(self) -> str | None: ...

    def __aiter__(self) -> AsyncIterator[str]: ...


class ChatClient(Protocol):
    """Agent 依赖的对话接口；ChatModel 是它的 LiteLLM 实现，测试里可以换成替身。"""

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult: ...

    def stream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatStream: ...

    async def acomplete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult: ...

    def astream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncChatStream: ...


class LiteLLMChatStream:
    """消费 Router 的流式响应，并在结束时汇总用量。"""

    def __init__(
        self,
        router: Any,
        logical_model: str,
        messages: list[ChatMessage],
        temperature: float | None,
        max_tokens: int | None,
    ) -> None:
        self._router = router
        self._logical_model = logical_model
        self._messages = messages
        self._temperature = temperature
        self._max_tokens = max_tokens
        self.usage = Usage()
        self.model = logical_model
        self.estimated = False
        self.usage_status = "unknown"
        self.call_id = RunLedger.new_call_id()

    def __iter__(self) -> Iterator[str]:
        options: dict[str, Any] = {"stream": True, "stream_options": {"include_usage": True}}
        if self._temperature is not None:
            options["temperature"] = self._temperature
        if self._max_tokens is not None:
            options["max_tokens"] = self._max_tokens
        request = {
            "model": self._logical_model,
            "messages": [{"role": m.role, "content": m.content} for m in self._messages],
            **options,
        }
        parts: list[str] = []
        reported = Usage()
        try:
            for chunk in self._router.completion(**request):
                chunk_usage = usage_from(getattr(chunk, "usage", None))
                if chunk_usage.total_tokens or chunk_usage.prompt_tokens:
                    reported = chunk_usage
                model = getattr(chunk, "model", None)
                if model:
                    self.model = str(model)
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                text = getattr(delta, "content", None)
                if text:
                    parts.append(str(text))
                    yield str(text)
        except Exception as exc:
            raise translate_litellm_error(exc) from exc
        self.usage, self.estimated, self.usage_status = finalize_usage_with_status(
            self.model, self._messages, "".join(parts), reported
        )


@asynccontextmanager
async def closing_chat_stream(stream: Any) -> AsyncIterator[None]:
    """关闭流并保留迭代失败或取消，显式关闭时仍报告清理错误。"""
    failed = False
    try:
        yield
    except BaseException as exc:
        failed = not isinstance(exc, GeneratorExit)
        raise
    finally:
        try:
            close = getattr(stream, "aclose", None)
            if close is not None:
                await close()
        except (Exception, CancelledError):
            if not failed:
                raise


class AsyncLiteLLMChatStream:
    """异步消费 Router 的流式响应，并在结束时汇总用量。"""

    def __init__(self, router: Any, request: dict[str, Any], messages: list[ChatMessage]) -> None:
        self._router = router
        self._request = request
        self._messages = messages
        self.usage = Usage()
        self.model = request["model"]
        self.estimated = False
        self.usage_status = "unknown"
        self.call_id = RunLedger.new_call_id()

    async def __aiter__(self) -> AsyncIterator[str]:
        parts: list[str] = []
        reported = Usage()
        started_upstream = False
        interrupted = False
        try:
            stream = await self._router.acompletion(**self._request)
            started_upstream = True
            async with closing_chat_stream(stream):
                async for chunk in stream:
                    chunk_usage = usage_from(getattr(chunk, "usage", None))
                    if chunk_usage.total_tokens or chunk_usage.prompt_tokens:
                        reported = chunk_usage
                    model = getattr(chunk, "model", None)
                    if model:
                        self.model = str(model)
                    choices = getattr(chunk, "choices", None)
                    if not choices:
                        continue
                    delta = getattr(choices[0], "delta", None)
                    text = getattr(delta, "content", None)
                    if text:
                        parts.append(str(text))
                        yield parts[-1]
        except BaseException as exc:
            interrupted = True
            if isinstance(exc, (CancelledError, GeneratorExit)):
                raise
            raise translate_litellm_error(exc) from exc
        finally:
            self.usage, self.estimated, self.usage_status = finalize_usage_with_status(
                self.model, self._messages, "".join(parts), reported
            )
            if started_upstream or parts or self.usage.total_tokens:
                record_current_usage(
                    call_id=self.call_id,
                    model=self.model,
                    usage=self.usage,
                    usage_status=self.usage_status,
                    estimated=self.estimated,
                    completed=not interrupted,
                    interrupted=interrupted,
                )


class ChatModel:
    def __init__(self, router: Any, logical_model: str) -> None:
        self._router = router
        self.logical_model = logical_model

    def _request(
        self,
        messages: list[ChatMessage],
        temperature: float | None,
        max_tokens: int | None,
        *,
        timeout: float | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        if not messages:
            raise ValueError("messages 不能为空")
        options: dict[str, Any] = dict(extra)
        if timeout is not None:
            if timeout <= 0:
                raise ValueError("timeout 必须是正数")
            options["timeout"] = timeout
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            options["max_tokens"] = max_tokens
        return {
            "model": self.logical_model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            **options,
        }

    def stream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LiteLLMChatStream:
        """流式生成。连接阶段与中途出错都会翻译成统一异常。"""
        if not messages:
            raise ValueError("messages 不能为空")
        return LiteLLMChatStream(
            self._router, self.logical_model, messages, temperature, max_tokens
        )

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        request = self._request(messages, temperature, max_tokens, timeout=timeout)
        try:
            response = self._router.completion(**request)
        except Exception as exc:
            raise translate_litellm_error(exc) from exc
        return self._parse_completion_response(response, messages)

    async def acomplete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        request = self._request(messages, temperature, max_tokens, timeout=timeout)
        try:
            response = await self._router.acompletion(**request)
        except Exception as exc:
            raise translate_litellm_error(exc) from exc
        return self._parse_completion_response(response, messages)

    def astream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncLiteLLMChatStream:
        request = self._request(
            messages, temperature, max_tokens, stream=True, stream_options={"include_usage": True}
        )
        return AsyncLiteLLMChatStream(self._router, request, messages)

    def _parse_completion_response(self, response: Any, messages: list[ChatMessage]) -> ChatResult:
        try:
            choice = response.choices[0]
            text = choice.message.content or ""
        except (AttributeError, IndexError, TypeError) as exc:
            raise ModelResponseError("chat 响应缺少 choices[0].message.content。") from exc
        model = str(getattr(response, "model", None) or self.logical_model)
        usage, estimated, usage_status = finalize_usage_with_status(
            model, messages, str(text), usage_from(getattr(response, "usage", None))
        )
        call_id = RunLedger.new_call_id()
        record_current_usage(
            call_id=call_id,
            model=model,
            usage=usage,
            usage_status=usage_status,
            estimated=estimated,
            completed=True,
            interrupted=False,
        )
        return ChatResult(
            text=str(text),
            model=model,
            usage=usage,
            finish_reason=getattr(choice, "finish_reason", None),
            estimated=estimated,
            usage_status=usage_status,
            call_id=call_id,
        )
