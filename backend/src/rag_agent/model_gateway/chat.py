"""Chat 模型：经 LiteLLM Router 调用 completion（非流式）。"""

from __future__ import annotations

from typing import Any

from rag_agent.model_gateway.exceptions import ModelResponseError, translate_litellm_error
from rag_agent.models.schemas import ChatMessage, ChatResult, Usage


class ChatModel:
    def __init__(self, router: Any, logical_model: str) -> None:
        self._router = router
        self.logical_model = logical_model

    def complete(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatResult:
        if not messages:
            raise ValueError("messages 不能为空")
        options: dict[str, Any] = {}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            options["max_tokens"] = max_tokens
        try:
            response = self._router.completion(
                model=self.logical_model,
                messages=[{"role": m.role, "content": m.content} for m in messages],
                **options,
            )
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
