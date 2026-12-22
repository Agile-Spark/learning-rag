"""知识库管理后台 FastAPI 应用：uvicorn api.admin.app:app。

frontend 前端的 Vite 代理会去掉 /api 前缀，所以同一组路由同时挂在根路径和 /api 下。
除 /health 外，所有接口都要 admin token（Authorization: Bearer <token>）。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI

from api.admin.deps import (
    default_agent,
    default_chat,
    default_embedder,
    default_reranker,
    default_rewrite_chat,
)
from api.admin.routers import router
from api.admin.workers import spawn_ingestion_worker
from rag_agent.agent.deps import AgentDeps, RerankClient
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME, Settings, load_settings
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.migrate import migrate
from rag_agent.infrastructure.storage import Storage
from rag_agent.knowledge import jobs
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.embedding import Embedder
from rag_agent.rag.adapters.vector_store import build_vector_store


def create_app(
    settings: Settings | None = None,
    *,
    spawn_worker: Callable[[], None] | None = None,
    embedder_factory: Callable[[Settings], Embedder] | None = None,
    storage: Storage | None = None,
    chat_factory: Callable[[Settings], ChatClient] | None = None,
    rewrite_chat_factory: Callable[[Settings], ChatClient] | None = None,
    reranker_factory: Callable[[Settings], RerankClient] | None = None,
    agent_factory: Callable[[AgentDeps], AgentRuntime] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.settings is None:
            app.state.settings = load_settings()
        loaded: Settings = app.state.settings
        conn = connect(loaded.database_url)
        try:
            migrate(conn, loaded.schema)  # 库内 DDL 跟着应用启动走；缺 vector 扩展会在此报错
            store = DocumentStore(
                conn, loaded.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
            )
            jobs.recover_stale(store)
        finally:
            conn.close()
        # 引擎是惰性的，这里不会连库；向量表在第一次读写时由 PGVectorStore 自动建好。
        vector_store = build_vector_store(
            loaded.database_url, loaded.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
        )
        app.state.vector_store = vector_store
        try:
            yield
        finally:
            if app.state.agent is not None:
                app.state.agent.close()
            await vector_store.close()

    app = FastAPI(title="rag-kb-admin", lifespan=lifespan)
    app.state.settings = settings
    app.state.storage = storage
    app.state.spawn_worker = spawn_worker or spawn_ingestion_worker
    app.state.embedder_factory = embedder_factory or default_embedder
    app.state.embedder = None
    app.state.embedder_lock = threading.Lock()
    app.state.vector_store = None
    app.state.search = None
    app.state.search_lock = threading.Lock()
    app.state.chat_factory = chat_factory or default_chat
    app.state.rewrite_chat_factory = rewrite_chat_factory or default_rewrite_chat
    app.state.reranker_factory = reranker_factory or default_reranker
    app.state.agent_factory = agent_factory or default_agent
    app.state.agent = None
    app.state.agent_lock = threading.Lock()

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/health")
    def health_with_api_prefix() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(router)
    app.include_router(router, prefix="/api")
    return app


app = create_app()
