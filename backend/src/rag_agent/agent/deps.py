"""节点的依赖：检索服务、对话模型、重排模型、轨迹存储。运行时由 api 或测试注入。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from threading import Lock
from typing import Any, Protocol

from rag_agent.config import Settings
from rag_agent.config.settings import DEFAULT_SEARCH_EXECUTOR_MAX_WORKERS
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.models.schemas import RerankHit
from rag_agent.observability.traces import TraceStore
from rag_agent.rag.retrieval.retrievers import DocStoreFactory
from rag_agent.rag.retrieval.search import SearchService

_fallback_executor: ThreadPoolExecutor | None = None
_fallback_lock = Lock()


class RerankClient(Protocol):
    def rerank(
        self, query: str, documents: list[str], top_n: int | None = None
    ) -> list[RerankHit]: ...

    async def arerank(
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
    search_executor: ThreadPoolExecutor | None = None


def _get_fallback_executor() -> ThreadPoolExecutor:
    global _fallback_executor
    with _fallback_lock:
        if _fallback_executor is None:
            _fallback_executor = ThreadPoolExecutor(
                max_workers=DEFAULT_SEARCH_EXECUTOR_MAX_WORKERS,
                thread_name_prefix="nexa-search-fallback",
            )
        return _fallback_executor


async def run_in_search_executor[T](
    deps: AgentDeps, func: Callable[..., T], *args: Any, **kwargs: Any
) -> T:
    """在专用线程池执行同步检索或文档操作。"""
    executor = deps.search_executor or _get_fallback_executor()
    return await asyncio.get_running_loop().run_in_executor(
        executor, partial(func, *args, **kwargs)
    )
