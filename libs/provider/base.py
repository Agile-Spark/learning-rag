"""LLM Provider 统一接口。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from openai import OpenAI

from libs.provider.config import ProviderConfig


@dataclass
class LLMProvider:
    """统一封装 OpenAI 兼容客户端，屏蔽不同厂商初始化差异。"""

    name: str
    client: OpenAI
    config: ProviderConfig
    chat_model: str
    embedding_model: str | None = None

    def chat(
        self,
        messages: Sequence[dict[str, str]] | str,
        *,
        model: str | None = None,
        temperature: float = 0.3,
        **kwargs: Any,
    ) -> str:
        """发起一轮聊天补全并返回助手文本。

        参数:
            messages: OpenAI 风格消息列表，或直接传入用户文本字符串
            model: 覆盖默认聊天模型；为空则用 chat_model
            temperature: 采样温度，默认 0.3
            **kwargs: 透传给 chat.completions.create 的其他参数

        返回:
            助手回复的纯文本内容
        """
        if isinstance(messages, str):
            payload: list[dict[str, str]] = [{"role": "user", "content": messages}]
        else:
            payload = list(messages)

        response = self.client.chat.completions.create(
            model=model or self.chat_model,
            messages=payload,
            temperature=temperature,
            **kwargs,
        )
        content = response.choices[0].message.content
        return content or ""

    def embed(
        self,
        texts: str | Sequence[str],
        *,
        model: str | None = None,
        dimensions: int | None = None,
        **kwargs: Any,
    ) -> list[list[float]]:
        """生成文本向量（需 Provider 配置了 embedding 模型）。

        参数:
            texts: 单条文本或文本列表
            model: 覆盖默认 embedding 模型
            dimensions: 可选向量维度（部分模型支持）
            **kwargs: 透传给 embeddings.create 的其他参数

        返回:
            与输入顺序对应的向量列表

        抛出:
            ValueError: 当前 Provider 未配置 embedding 模型
        """
        emb_model = model or self.embedding_model
        if not emb_model:
            raise ValueError(f"Provider {self.name!r} 未配置 embedding 模型")

        inputs = [texts] if isinstance(texts, str) else list(texts)
        create_kwargs: dict[str, Any] = {
            "model": emb_model,
            "input": inputs,
            **kwargs,
        }
        if dimensions is not None:
            create_kwargs["dimensions"] = dimensions

        response = self.client.embeddings.create(**create_kwargs)
        # OpenAI 兼容接口可能不保证 data 顺序，按 index 排序更稳妥
        ordered = sorted(response.data, key=lambda item: item.index)
        return [item.embedding for item in ordered]
