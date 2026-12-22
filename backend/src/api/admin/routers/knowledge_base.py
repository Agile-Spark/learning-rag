"""知识库概况：名称、切分策略、模型、文档与块统计、worker 是否在跑。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from api.admin.deps import StoreDep, get_settings
from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME
from rag_agent.knowledge import jobs

router = APIRouter(tags=["knowledge-base"])


@router.get("/settings")
def get_kb_settings(request: Request, store: StoreDep) -> dict[str, Any]:
    settings = get_settings(request)
    return {
        "name": settings.kb_name,
        "description": settings.kb_description,
        "splitter_profile": settings.splitter_profile,
        "company_id": settings.company_id,
        "embedding_model": REAL_MODEL_NAME,
        "embedding_dim": EMBEDDING_DIM,
        "max_upload_mb": settings.max_upload_mb,
        "documents": store.document_count(),
        "chunks": store.chunk_total(),
        "status_counts": store.status_counts(),
        "busy": jobs.worker_running(store.conn, store.schema),
    }
