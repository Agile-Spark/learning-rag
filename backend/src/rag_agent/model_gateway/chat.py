"""Chat 模型：经 LiteLLM Router 调用 completion。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Protocol

from rag_agent.model_gateway.exceptions import ModelResponseError, translate_litellm_error
from rag_agent.model_gateway.usage import finalize_usage, usage_from
from rag_agent.models.schemas import ChatMessage, ChatResult, Usage


class ChatStream(Protocol):
    """一次流式生成。迭代产出文本增量；读完后 usage / model / estimated 才是最终值。"""

    usage: Usage
    model: str
    estimated: bool

    def __iter__(self) -> Iterator[str]: ...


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
        self.usage, self.estimated = finalize_usage(
            self.model, self._messages, "".join(parts), reported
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
        **extra: Any,
    ) -> dict[str, Any]:
        if not messages:
            raise ValueError("messages 不能为空")
        options: dict[str, Any] = dict(extra)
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
        request = self._request(messages, temperature, max_tokens)
        try:
            if timeout is None:
                response = self._router.completion(**request)
            else:
                if timeout <= 0:
                    raise ValueError("timeout 必须是正数")
                response = self._router.completion(**request, timeout=timeout)
        except ValueError:
            raise
        except Exception as exc:
            raise translate_litellm_error(exc) from exc
        try:
            choice = response.choices[0]
            text = choice.message.content or ""
        except (AttributeError, IndexError, TypeError) as exc:
            raise ModelResponseError("chat 响应缺少 choices[0].message.content。") from exc
        model = str(getattr(response, "model", None) or self.logical_model)
        usage, estimated = finalize_usage(
            model, messages, str(text), usage_from(getattr(response, "usage", None))
        )
        return ChatResult(
            text=str(text),
            model=model,
            usage=usage,
            finish_reason=getattr(choice, "finish_reason", None),
            estimated=estimated,
        )
