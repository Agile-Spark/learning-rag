"""按业务领域拆分的路由：knowledge_base（知识库概况）、documents（文档管理）、search（检索调试）、
chat（Agent 对话与用量）。

新增领域时在这里 include 即可；统一要求 admin token（/health 除外，它在 app.py 里）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from api.admin.deps import require_token
from api.admin.routers import chat, documents, knowledge_base, search

router = APIRouter(dependencies=[Depends(require_token)])
router.include_router(knowledge_base.router)
router.include_router(documents.router)
router.include_router(search.router)
router.include_router(chat.router)
