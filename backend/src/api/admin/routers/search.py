"""检索调试：只返回 top_k 块与分数，不做问答。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.admin.deps import SearchServiceDep
from rag_agent.model_gateway.exceptions import ModelGatewayError, ModelUnavailableError

router = APIRouter(tags=["search"])


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=50)
    # 默认 vector 以保持旧调用方行为不变；管理后台页面显式选择 hybrid。
    mode: Literal["vector", "bm25", "hybrid"] = "vector"


def _round_or_none(value: float | None) -> float | None:
    return None if value is None else round(float(value), 4)


@router.post("/search")
def search(body: SearchRequest, service: SearchServiceDep) -> dict[str, Any]:
    """mode：vector | bm25 | hybrid（RRF 融合）。"""
    try:
        hits = service.search(body.query, body.top_k, body.mode)
    except ModelUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except ModelGatewayError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return {
        "query": body.query,
        "top_k": body.top_k,
        "mode": body.mode,
        "results": [
            {
                "rank": rank,
                "score": round(float(hit["score"]), 4),
                "vector_rank": hit["vector_rank"],
                "vector_score": _round_or_none(hit["vector_score"]),
                "bm25_rank": hit["bm25_rank"],
                "bm25_score": _round_or_none(hit["bm25_score"]),
                "doc_id": hit["doc_id"],
                "title": hit["title"],
                "category": hit["category"],
                "article_no": hit["metadata"].get("article_no", ""),
                "page": hit["metadata"].get("page"),
                "chunk_id": hit["chunk_id"],
                "text": hit["text"],
                "metadata": hit["metadata"],
            }
            for rank, hit in enumerate(hits, start=1)
        ],
    }
