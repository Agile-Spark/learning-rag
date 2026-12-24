"""节点的依赖：检索服务、对话模型、重排模型、轨迹存储。运行时由 api 或测试注入。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from rag_agent.config import Settings
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.models.schemas import RerankHit
from rag_agent.observability.traces import TraceStore
from rag_agent.rag.retrieval.retrievers import DocStoreFactory
from rag_agent.rag.retrieval.search import SearchService


class RerankClient(Protocol):
    def rerank(
        self, query: str, documents: list[str], top_n: int | None = None
    ) -> list[RerankHit]: ...


@dataclass
class AgentDeps:
    settings: Settings
    search: SearchService
    chat: ChatClient
    docs: DocStoreFactory
    rewrite_chat: ChatClient | None = None  # 问题改写专用；None 时用 chat
    judge_chat: ChatClient | None = None  # 语义裁判专用；None 时用 chat
    reranker: RerankClient | None = None
    traces: TraceStore | None = None
