"""Embedding 模型。

Embedder 是入库与检索依赖的接口；LiteLLMEmbedder 经 LiteLLM Router 调用 embedding 逻辑模型。
向量库按 BGE-M3 / 1024 维建表并绑定 schema，所以逻辑模型背后必须是输出 1024 维的 BGE-M3，
维度不符直接报错，不静默写入。
"""

from __future__ import annotations

import math
from typing import Any, Protocol

from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME
from rag_agent.model_gateway.exceptions import ModelResponseError, translate_litellm_error
from rag_agent.model_gateway.responses import field

DEFAULT_BATCH_SIZE = 64


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]:
        """返回与 texts 等长的向量列表。"""
        ...


class LiteLLMEmbedder:
    # 对外声明的是底层模型身份（用于 schema 绑定校验），不是配置里的逻辑名。
    model_name = REAL_MODEL_NAME
    dim = EMBEDDING_DIM

    def __init__(self, router: Any, logical_model: str, batch_size: int = DEFAULT_BATCH_SIZE):
        if batch_size < 1:
            raise ValueError("batch_size 必须为正整数")
        self._router = router
        self.logical_model = logical_model
        self.batch_size = batch_size

    def check_available(self) -> None:
        """用一条短文本探测模型，不可用时抛统一异常。"""
        self.embed(["ping"])

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            vectors.extend(self._embed_batch(texts[start : start + self.batch_size]))
        return vectors

    def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        try:
            response = self._router.embedding(model=self.logical_model, input=batch)
        except Exception as exc:
            raise translate_litellm_error(exc) from exc
        data = getattr(response, "data", None)
        if not isinstance(data, list) or len(data) != len(batch):
            raise ModelResponseError(
                f"embedding 响应条数不符：期望 {len(batch)}，收到 "
                f"{len(data) if isinstance(data, list) else data!r}。"
            )
        try:
            ordered = sorted(data, key=lambda item: field(item, "index"))
            vectors = [[float(x) for x in field(item, "embedding")] for item in ordered]
        except (KeyError, AttributeError, TypeError, ValueError) as exc:
            raise ModelResponseError("embedding 响应缺少 index 或 embedding 字段。") from exc
        for vector in vectors:
            if len(vector) != self.dim:
                raise ModelResponseError(
                    f"embedding 维度不符：期望 {self.dim}，逻辑模型 {self.logical_model!r} "
                    f"返回 {len(vector)}。向量库按 {REAL_MODEL_NAME} / {self.dim} 维绑定，"
                    "请检查模型配置里该逻辑模型指向的底层模型。"
                )
        return [_normalize(vector) for vector in vectors]


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]
