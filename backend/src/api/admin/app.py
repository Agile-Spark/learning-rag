"""知识库管理后台 FastAPI 应用：uvicorn api.admin.app:app。

frontend 前端的 Vite 代理会去掉 /api 前缀，所以同一组路由同时挂在根路径和 /api 下。
除健康检查与登录入口外，业务接口都要个人登录会话。
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.admin.deps import (
    default_agent,
    default_chat,
    default_embedder,
    default_reranker,
    default_rewrite_chat,
)
from api.admin.routers import assert_routes_classified, include_business_routers
from api.admin.security import LoginLimiter
from api.admin.workers import spawn_ingestion_worker
from rag_agent.agent.chat_sessions import ChatSessionService, LeaseKeeper
from rag_agent.agent.checkpoints import aopen_checkpointer
from rag_agent.agent.deps import AgentDeps, RerankClient
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME, Settings, load_settings
from rag_agent.identity.clock import SystemClock
from rag_agent.infrastructure.db.connect import connect, open_db_pool
from rag_agent.infrastructure.db.migrate import migrate
from rag_agent.infrastructure.storage import Storage
from rag_agent.knowledge import jobs
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.embedding import Embedder
from rag_agent.rag.adapters.vector_store import build_vector_store

_DOC_PATHS = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}
_PUBLIC_CACHE_PATHS = {"/health", "/api/health"}
logger = logging.getLogger("uvicorn.error").getChild(__name__)


class _NoStoreProtected:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in _PUBLIC_CACHE_PATHS:
            await self.app(scope, receive, send)
            return
        response_started = False

        async def send_no_store(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_no_store)
        except HTTPException:
            raise
        except Exception:
            if response_started:
                raise
            response = JSONResponse(
                status_code=500,
                content={"detail": "服务内部错误，请稍后重试。"},
            )
            await response(scope, receive, send_no_store)


def _sanitize_validation(errors: list[dict]) -> list[dict]:
    cleaned = []
    for item in errors:
        loc = item.get("loc") or ()
        cleaned.append(
            {
                "type": item.get("type"),
                "loc": list(loc),
                "msg": item.get("msg"),
            }
        )
    return cleaned


def _docs_enabled(settings: Settings | None) -> bool:
    if settings is not None:
        return settings.app_env != "production"
    try:
        return load_settings().app_env != "production"
    except Exception:  # noqa: BLE001
        return False


def _disable_docs(app: FastAPI) -> None:
    app.docs_url = None
    app.redoc_url = None
    app.openapi_url = None
    app.router.routes = [
        route for route in app.router.routes if getattr(route, "path", None) not in _DOC_PATHS
    ]


def create_app(
    settings: Settings | None = None,
    *,
    spawn_worker: Callable[[], None] | None = None,
    embedder_factory: Callable[[Settings], Embedder] | None = None,
    storage: Storage | None = None,
    chat_factory: Callable[[Settings], ChatClient] | None = None,
    rewrite_chat_factory: Callable[[Settings], ChatClient] | None = None,
    reranker_factory: Callable[[Settings], RerankClient] | None = None,
    agent_factory: Callable[[AgentDeps], AgentRuntime | Awaitable[AgentRuntime]] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.settings is None:
            app.state.settings = load_settings()
        loaded: Settings = app.state.settings
        if loaded.app_env == "production":
            _disable_docs(app)
        conn = connect(loaded.database_url)
        try:
            migrate(conn, loaded.schema)
            store = DocumentStore(
                conn, loaded.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
            )
            jobs.recover_stale(store)
        finally:
            conn.close()
        async with AsyncExitStack() as resources:
            vector_store = None

            async def close_vector_store() -> None:
                if vector_store is not None:
                    await vector_store.close()

            resources.push_async_callback(close_vector_store)
            db_pool = open_db_pool(
                loaded.database_url,
                max_size=loaded.db_pool_max_size,
                timeout=loaded.db_pool_timeout_seconds,
            )
            app.state.db_pool = db_pool
            resources.callback(db_pool.close)
            recovered = ChatSessionService(
                loaded.database_url,
                loaded.schema,
                lease_ttl_seconds=loaded.chat_session_lease_ttl_seconds,
                pool=db_pool,
            ).recover_stale()
            logger.info("启动时回收过期会话租约 %d 条", recovered)
            checkpoint_pool, checkpointer = await aopen_checkpointer(
                loaded.database_url,
                loaded.schema,
                max_size=loaded.checkpoint_pool_max_size,
                timeout=loaded.checkpoint_pool_timeout_seconds,
            )
            app.state.checkpoint_pool = checkpoint_pool
            app.state.checkpointer = checkpointer
            resources.push_async_callback(checkpoint_pool.close)
            search_executor = ThreadPoolExecutor(
                max_workers=loaded.search_executor_max_workers, thread_name_prefix="nexa-search"
            )
            app.state.search_executor = search_executor
            resources.callback(search_executor.shutdown, wait=True)
            app.state.chat_semaphore = asyncio.Semaphore(loaded.chat_max_active_graphs)
            chat_tasks: set[asyncio.Task[None]] = set()
            app.state.chat_tasks = chat_tasks
            app.state.chat_stopping = False
            app.state.agent_lock = asyncio.Lock()
            app.state.agent = None
            app.state.search = None
            lease_keeper = LeaseKeeper(
                loaded.database_url,
                loaded.schema,
                lease_ttl_seconds=loaded.chat_session_lease_ttl_seconds,
                heartbeat_interval_seconds=loaded.chat_session_heartbeat_interval_seconds,
                lease_max_seconds=loaded.chat_session_lease_max_seconds,
            )
            app.state.lease_keeper = lease_keeper

            async def close_agent() -> None:
                if app.state.agent is not None:
                    await app.state.agent.aclose()

            resources.push_async_callback(close_agent)
            resources.callback(lease_keeper.stop)
            lease_keeper.start()
            vector_store = build_vector_store(
                loaded.database_url, loaded.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
            )
            app.state.vector_store = vector_store
            try:
                yield
            finally:
                app.state.chat_stopping = True
                await asyncio.gather(*chat_tasks, return_exceptions=True)

    docs = _docs_enabled(settings)
    app = FastAPI(
        title="rag-kb-admin",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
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
    app.state.clock = SystemClock()
    app.state.login_limiter = LoginLimiter()
    app.state.checkpointer = None
    app.state.checkpoint_pool = None
    app.state.lease_keeper = None
    app.state.db_pool = None

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(_sanitize_validation(exc.errors()))},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(Exception)
    async def unhandled_handler(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=500,
            content={"detail": "服务内部错误，请稍后重试。"},
            headers={"Cache-Control": "no-store"},
        )

    app.add_middleware(_NoStoreProtected)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/health")
    def health_with_api_prefix() -> dict[str, str]:
        return {"status": "ok"}

    include_business_routers(app)
    assert_routes_classified(app)
    return app


app = create_app()
