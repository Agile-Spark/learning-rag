"""把项目里的 Embedder（BGE-M3 本地模型，或测试夹具）适配成 LlamaIndex 的 BaseEmbedding。

沿用原来的本地权重路径、设备选择和归一化，LlamaIndex 只负责调用。
"""

from __future__ import annotations

from typing import Any

from llama_index.core.base.embeddings.base import BaseEmbedding
from pydantic import PrivateAttr

from rag_agent.model_gateway.embedding import Embedder

# LlamaIndex 一次传给 _get_text_embeddings 的条数；底层 embedder 自己还会按 batch_size 再分批。
EMBED_CALL_BATCH = 64


class LlamaEmbedding(BaseEmbedding):
    _embedder: Any = PrivateAttr()

    def __init__(self, embedder: Embedder, **kwargs: Any) -> None:
        super().__init__(
            model_name=embedder.model_name, embed_batch_size=EMBED_CALL_BATCH, **kwargs
        )
        self._embedder = embedder

    @classmethod
    def class_name(cls) -> str:
        return "RagLlamaEmbedding"

    @property
    def embedder(self) -> Embedder:
        return self._embedder

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._embedder.embed([query])[0]

    async def _aget_query_embedding(self, query: str) -> list[float]:
        return self._get_query_embedding(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._embedder.embed([text])[0]

    def _get_text_embeddings(self, texts: list[str]) -> list[list[float]]:
        return self._embedder.embed(texts)
