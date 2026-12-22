"""Chat 模型：经 LiteLLM Router 调用 completion（非流式）。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Protocol

from rag_agent.model_gateway.exceptions import ModelResponseError, translate_litellm_error
from rag_agent.models.schemas import ChatMessage, ChatResult, Usage


class ChatClient(Protocol):
    """Agent 依赖的对话接口；ChatModel 是它的 LiteLLM 实现，测试里可以换成替身。"""

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatResult: ...

    def stream(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]: ...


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
    ) -> Iterator[str]:
        """流式生成，逐段返回文本增量。连接阶段与中途出错都会翻译成统一异常。"""
        request = self._request(messages, temperature, max_tokens, stream=True)
        try:
            for chunk in self._router.completion(**request):
                choices = getattr(chunk, "choices", None)
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                text = getattr(delta, "content", None)
                if text:
                    yield str(text)
        except Exception as exc:
            raise translate_litellm_error(exc) from exc

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatResult:
        request = self._request(messages, temperature, max_tokens)
        try:
            response = self._router.completion(**request)
        except Exception as exc:
            raise translate_litellm_error(exc) from exc
        try:
            choice = response.choices[0]
            text = choice.message.content or ""
        except (AttributeError, IndexError, TypeError) as exc:
            raise ModelResponseError("chat 响应缺少 choices[0].message.content。") from exc
        usage = getattr(response, "usage", None)
        return ChatResult(
            text=str(text),
            model=str(getattr(response, "model", None) or self.logical_model),
            usage=Usage(
                prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                total_tokens=int(getattr(usage, "total_tokens", 0) or 0),
            ),
            finish_reason=getattr(choice, "finish_reason", None),
        )
