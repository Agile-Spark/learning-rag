"""依赖注入：配置、鉴权、数据库、向量库、文件存储、检索服务。

这些对象都挂在 app.state 上（由 app.py 在创建应用与 lifespan 里准备），这里只负责按请求取出。
"""

from __future__ import annotations

import hmac
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from llama_index.vector_stores.postgres import PGVectorStore

from rag_agent.agent.deps import AgentDeps, RerankClient
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME, ConfigError, Settings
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


def require_token(request: Request) -> None:
    settings = get_settings(request)
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode("utf-8"), settings.admin_token.encode("utf-8")
    ):
        raise HTTPException(
            status_code=401,
            detail="缺少或无效的 admin token。",
            headers={"WWW-Authenticate": "Bearer"},
        )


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


def default_reranker(settings: Settings) -> RerankClient:
    return shared_gateway(settings).reranker()


def default_agent(deps: AgentDeps) -> AgentRuntime:
    return AgentRuntime.create(deps)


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


def get_agent(request: Request) -> AgentRuntime:
    """第一次对话时才创建：连接池、checkpointer 建表、模型都在这一步准备好。"""
    app = request.app
    with app.state.agent_lock:
        if app.state.agent is None:
            settings = get_settings(request)
            try:
                chat = app.state.chat_factory(settings)
                rewrite_chat = (
                    app.state.rewrite_chat_factory(settings) if settings.rewrite_model else None
                )
                reranker = app.state.reranker_factory(settings) if settings.agent_rerank else None
                deps = AgentDeps(
                    settings=settings,
                    search=get_search_service(request),
                    chat=chat,
                    rewrite_chat=rewrite_chat,
                    docs=lambda: open_documents(settings),
                    reranker=reranker,
                    traces=TraceStore(settings.database_url, settings.schema),
                )
                app.state.agent = app.state.agent_factory(deps)
            except (ModelGatewayError, ConfigError) as exc:
                raise HTTPException(status_code=503, detail=f"对话模型不可用：{exc}") from None
        return app.state.agent


StoreDep = Annotated[DocumentStore, Depends(get_store)]
VectorStoreDep = Annotated[PGVectorStore, Depends(get_vector_store)]
StorageDep = Annotated[Storage, Depends(get_storage)]
SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]
AgentDep = Annotated[AgentRuntime, Depends(get_agent)]
