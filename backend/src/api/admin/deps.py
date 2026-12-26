"""依赖注入：配置、鉴权、数据库、向量库、文件存储、检索服务。

这些对象都挂在 app.state 上（由 app.py 在创建应用与 lifespan 里准备），这里只负责按请求取出。
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from langgraph.checkpoint.base import BaseCheckpointSaver
from llama_index.vector_stores.postgres import PGVectorStore

from api.admin.security import (
    WRITE_METHODS,
    auth_service,
    load_principal,
    require_trusted_origin,
    should_touch,
)
from rag_agent.agent.deps import AgentDeps, RerankClient
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME, ConfigError, Settings
from rag_agent.identity.errors import AuthStoreError
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.storage import LocalStorage, Storage
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.client import ModelGateway
from rag_agent.model_gateway.embedding import Embedder
from rag_agent.model_gateway.exceptions import ModelGatewayError, ModelUnavailableError
from rag_agent.observability.traces import TraceStore
from rag_agent.rag.adapters.embedding import LlamaEmbedding
from rag_agent.rag.retrieval.search import SearchService


def get_settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        raise HTTPException(status_code=503, detail="服务尚未完成初始化。")
    return settings


def require_login(request: Request) -> None:
    load_principal(request, touch=False, csrf=True)
    if request.method in WRITE_METHODS:
        require_trusted_origin(request, get_settings(request))
    if should_touch(request):
        try:
            auth_service(request).touch(request.state.principal.token_digest)
        except AuthStoreError as exc:
            raise HTTPException(status_code=503, detail="认证服务暂不可用。") from exc


def require_admin(request: Request) -> None:
    require_login(request)
    if not request.state.principal.is_admin:
        raise HTTPException(status_code=403, detail="没有权限执行该操作。")


def get_checkpointer(request: Request) -> BaseCheckpointSaver:
    checkpointer = getattr(request.app.state, "checkpointer", None)
    if checkpointer is None:
        raise HTTPException(status_code=503, detail="服务尚未完成初始化。")
    return checkpointer


def get_search_executor(request: Request) -> ThreadPoolExecutor:
    return request.app.state.search_executor


def get_chat_semaphore(request: Request) -> asyncio.Semaphore:
    return request.app.state.chat_semaphore


@contextmanager
def open_documents(settings: Settings) -> Iterator[DocumentStore]:
    conn = connect(settings.database_url)
    try:
        yield DocumentStore(conn, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM)
    finally:
        conn.close()


def get_store(request: Request) -> Iterator[DocumentStore]:
    with open_documents(get_settings(request)) as store:
        yield store


def get_vector_store(request: Request) -> PGVectorStore:
    vector_store = getattr(request.app.state, "vector_store", None)
    if vector_store is None:
        raise HTTPException(status_code=503, detail="服务尚未完成初始化。")
    return vector_store


def get_storage(request: Request) -> Storage:
    storage = getattr(request.app.state, "storage", None)
    if storage is None:
        storage = LocalStorage(get_settings(request).upload_dir)
        request.app.state.storage = storage
    return storage


@lru_cache(maxsize=4)
def shared_gateway(settings: Settings) -> ModelGateway:
    """同一份配置只建一个 ModelGateway，让 litellm.Router 在 embedding / chat / rerank 间复用。"""
    return ModelGateway(settings)


def default_embedder(settings: Settings) -> Embedder:
    try:
        return shared_gateway(settings).embedder()
    except ConfigError as exc:  # 模型配置有误是运维问题，按「模型不可用」返回 503 并带上原因
        raise ModelUnavailableError(str(exc)) from exc


def default_chat(settings: Settings) -> ChatClient:
    return shared_gateway(settings).chat()


def default_rewrite_chat(settings: Settings) -> ChatClient:
    """问题改写专用模型（RAG_REWRITE_MODEL）；与聊天模型共用同一个 Router。"""
    return shared_gateway(settings).chat(settings.rewrite_model)


def default_judge_chat(settings: Settings) -> ChatClient:
    """语义裁判专用模型（RAG_JUDGE_MODEL）；与聊天模型共用同一个 Router。"""
    return shared_gateway(settings).chat(settings.judge_model)


def default_reranker(settings: Settings) -> RerankClient:
    return shared_gateway(settings).reranker()


async def default_agent(
    deps: AgentDeps, *, checkpointer: BaseCheckpointSaver | None = None
) -> AgentRuntime:
    return await AgentRuntime.acreate(deps, checkpointer=checkpointer)


def _embedder(app: FastAPI) -> Embedder:
    with app.state.embedder_lock:
        if app.state.embedder is None:
            app.state.embedder = app.state.embedder_factory(app.state.settings)
        return app.state.embedder


def get_search_service(request: Request) -> SearchService:
    app = request.app
    with app.state.search_lock:
        if app.state.search is None:
            settings = get_settings(request)
            app.state.search = SearchService(
                get_vector_store(request),
                lambda: open_documents(settings),
                lambda: LlamaEmbedding(_embedder(app)),
                settings.bm25_tokenizer,
            )
        return app.state.search


async def get_agent(request: Request) -> AgentRuntime:
    """第一次对话时才装配图与模型。"""
    app = request.app
    async with app.state.agent_lock:
        if app.state.agent is None:
            settings = get_settings(request)

            def build_deps() -> AgentDeps:
                chat = app.state.chat_factory(settings)
                rewrite_chat = (
                    app.state.rewrite_chat_factory(settings) if settings.rewrite_model else None
                )
                judge_chat = default_judge_chat(settings) if settings.judge_model else None
                reranker = app.state.reranker_factory(settings) if settings.agent_rerank else None
                return AgentDeps(
                    settings=settings,
                    search=get_search_service(request),
                    chat=chat,
                    rewrite_chat=rewrite_chat,
                    judge_chat=judge_chat,
                    docs=lambda: open_documents(settings),
                    reranker=reranker,
                    search_executor=get_search_executor(request),
                    traces=TraceStore(
                        settings.database_url,
                        settings.schema,
                        pool=getattr(request.app.state, "db_pool", None),
                    ),
                )

            try:
                deps = await asyncio.get_running_loop().run_in_executor(
                    get_search_executor(request), build_deps
                )
                factory = app.state.agent_factory
                agent = (
                    factory(deps, checkpointer=get_checkpointer(request))
                    if factory is default_agent
                    else factory(deps)
                )
                app.state.agent = await agent if inspect.isawaitable(agent) else agent
            except (ModelGatewayError, ConfigError):
                raise HTTPException(
                    status_code=503, detail="对话模型暂不可用，请稍后重试。"
                ) from None
        return app.state.agent


StoreDep = Annotated[DocumentStore, Depends(get_store)]
VectorStoreDep = Annotated[PGVectorStore, Depends(get_vector_store)]
StorageDep = Annotated[Storage, Depends(get_storage)]
SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]
AgentDep = Annotated[AgentRuntime, Depends(get_agent)]
LoginDep = Annotated[None, Depends(require_login)]
AdminDep = Annotated[None, Depends(require_admin)]
