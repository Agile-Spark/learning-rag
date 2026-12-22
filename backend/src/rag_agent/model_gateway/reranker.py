"""Reranker：经 LiteLLM Router 调用 rerank（query + documents → 相关度）。

LiteLLM Router 只提供异步的 arerank，所以异步调用方用 arerank，同步调用方用 rerank
（内部 asyncio.run，不能在已经运行的事件循环里调用）。
"""

from __future__ import annotations

import asyncio
from typing import Any

from rag_agent.model_gateway.exceptions import ModelResponseError, translate_litellm_error
from rag_agent.model_gateway.responses import field
from rag_agent.models.schemas import RerankHit


class Reranker:
    def __init__(self, router: Any, logical_model: str) -> None:
        self._router = router
        self.logical_model = logical_model

    def rerank(self, query: str, documents: list[str], top_n: int | None = None) -> list[RerankHit]:
        return asyncio.run(self.arerank(query, documents, top_n))

    async def arerank(
        self, query: str, documents: list[str], top_n: int | None = None
    ) -> list[RerankHit]:
        """按相关度从高到低返回，index 是 documents 里的下标。"""
        if not documents:
            return []
        try:
            response = await self._router.arerank(
                model=self.logical_model, query=query, documents=documents, top_n=top_n
            )
        except Exception as exc:
            raise translate_litellm_error(exc) from exc
        results = getattr(response, "results", None)
        if not isinstance(results, list):
            raise ModelResponseError("rerank 响应缺少 results。")
        try:
            hits = [
                RerankHit(
                    index=int(field(item, "index")), score=float(field(item, "relevance_score"))
                )
                for item in results
            ]
        except (KeyError, AttributeError, TypeError, ValueError) as exc:
            raise ModelResponseError("rerank 响应缺少 index 或 relevance_score。") from exc
        if any(not 0 <= hit.index < len(documents) for hit in hits):
            raise ModelResponseError("rerank 响应里的 index 超出 documents 范围。")
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:top_n] if top_n is not None else hits
