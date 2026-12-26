from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from llama_index.vector_stores.postgres import PGVectorStore
from starlette.datastructures import Headers
from starlette.types import Send
from tests.support.fake_embedder import FakeEmbedder

from api.admin.app import create_app
from rag_agent.config import Settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.identity.errors import ConflictError
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.migrate import migrate
from rag_agent.infrastructure.db.schema import drop_schema, vector_extension_installed
from rag_agent.infrastructure.storage import LocalStorage
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.knowledge.jobs import run_worker
from rag_agent.rag.adapters.vector_store import build_vector_store, close_vector_store

TEST_ORIGIN = "http://testserver"
ADMIN_USER = "admin1"
ADMIN_PASSWORD = "password12"
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _database_url() -> str | None:
    value = os.environ.get("DATABASE_URL", "").strip()
    return value or None


@pytest.fixture
def database_url() -> str:
    url = _database_url()
    if not url:
        pytest.skip("未设置 DATABASE_URL，跳过集成测试")
    try:
        conn = connect(url)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"无法连接 PostgreSQL：{exc}")
    try:
        if not vector_extension_installed(conn):
            pytest.skip("当前库没有 vector 扩展")
    finally:
        conn.close()
    return url


@pytest.fixture
def temp_schema(database_url: str) -> Iterator[str]:
    schema = f"ingest_test_{uuid.uuid4().hex[:12]}"
    conn = connect(database_url)
    try:
        migrate(conn, schema)
        yield schema
    finally:
        drop_schema(conn, schema)
        conn.close()


@pytest.fixture
def store(database_url: str, temp_schema: str) -> Iterator[DocumentStore]:
    conn = connect(database_url)
    try:
        yield DocumentStore(conn, temp_schema, model_name="fake", dim=1024)
    finally:
        conn.close()


@pytest.fixture
def vector_store(database_url: str, temp_schema: str) -> Iterator[PGVectorStore]:
    instance = build_vector_store(database_url, temp_schema, model_name="fake", dim=1024)
    try:
        yield instance
    finally:
        close_vector_store(instance)


@pytest.fixture
def kb_settings(database_url: str, temp_schema: str, tmp_path: Path) -> Settings:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    return Settings(
        database_url=database_url,
        data_dir=data_dir,
        model_cache=tmp_path,
        schema=temp_schema,
        kb_name="测试库",
        splitter_profile="auto",
        kb_description="测试描述",
        company_id="T01",
        max_upload_mb=1,
        trusted_origins=(TEST_ORIGIN,),
        cookie_secure=False,
        cookie_name="nexa_session",
    )


class InlineWorker:
    """测试里代替子进程：同步跑一次 run_worker。enabled=False 时模拟「worker 还没起来」。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.enabled = True
        self.calls = 0
        self.summaries: list[dict] = []

    def __call__(self) -> None:
        self.calls += 1
        if not self.enabled:
            return
        conn = connect(self.settings.database_url)
        try:
            store = DocumentStore(conn, self.settings.schema, model_name="fake", dim=1024)
            vector_store = build_vector_store(
                self.settings.database_url, self.settings.schema, model_name="fake", dim=1024
            )
            try:
                self.summaries.append(
                    run_worker(
                        conn,
                        store,
                        vector_store,
                        self.settings,
                        FakeEmbedder(),
                        LocalStorage(self.settings.upload_dir),
                    )
                )
            finally:
                close_vector_store(vector_store)
        finally:
            conn.close()


@pytest.fixture
def worker(kb_settings: Settings) -> InlineWorker:
    return InlineWorker(kb_settings)


class BrowserClient:
    """带 Origin / CSRF 的测试客户端，模拟浏览器同源请求。"""

    def __init__(self, inner: TestClient) -> None:
        self.inner = inner
        self.app = inner.app
        self.csrf_token = ""

    def request(self, method: str, url: str, **kwargs: Any):
        headers = Headers(kwargs.pop("headers", None))
        mutable = dict(headers)
        if method.upper() in WRITE_METHODS:
            mutable.setdefault("origin", TEST_ORIGIN)
        if self.csrf_token:
            mutable.setdefault("x-csrf-token", self.csrf_token)
        kwargs["headers"] = mutable
        return self.inner.request(method, url, **kwargs)

    def get(self, url: str, **kwargs: Any):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any):
        return self.request("POST", url, **kwargs)

    def patch(self, url: str, **kwargs: Any):
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any):
        return self.request("DELETE", url, **kwargs)

    def _login_request(self, username: str, password: str):
        return self.inner.post(
            "/auth/login",
            json={"username": username, "password": password},
            headers={
                "Origin": TEST_ORIGIN,
                "X-Nexa-Request": "1",
                "Content-Type": "application/json",
            },
        )

    def login(self, username: str, password: str):
        response = self._login_request(username, password)
        if response.status_code == 200:
            self.csrf_token = response.json()["csrf_token"]
        return response


class AsyncBrowserClient(BrowserClient):
    def __init__(self, inner: httpx.AsyncClient, app: FastAPI) -> None:
        self.inner = inner
        self.app = app
        self.csrf_token = ""

    async def login(self, username: str, password: str):
        response = await self._login_request(username, password)
        if response.status_code == 200:
            self.csrf_token = response.json()["csrf_token"]
        return response


async def call_chat_asgi(
    client: AsyncBrowserClient,
    body: dict[str, str],
    disconnected: asyncio.Event,
    send: Send,
    *,
    disconnect_received: asyncio.Event | None = None,
) -> None:
    request = client.inner.build_request(
        "POST",
        "/chat",
        json=body,
        headers={"origin": TEST_ORIGIN, "x-csrf-token": client.csrf_token},
    )
    body_received = False

    async def receive():
        nonlocal body_received
        if not body_received:
            body_received = True
            return {"type": "http.request", "body": request.content, "more_body": False}
        await disconnected.wait()
        if disconnect_received is not None:
            disconnect_received.set()
        return {"type": "http.disconnect"}

    await client.app(
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "scheme": "http",
            "method": "POST",
            "path": "/chat",
            "raw_path": b"/chat",
            "query_string": b"",
            "headers": [(name.lower(), value) for name, value in request.headers.raw],
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 54321),
        },
        receive,
        send,
    )


@asynccontextmanager
async def authenticated_browser(app: FastAPI) -> AsyncIterator[AsyncBrowserClient]:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=TEST_ORIGIN) as inner,
    ):
        browser = AsyncBrowserClient(inner, app)
        assert (await browser.login(ADMIN_USER, ADMIN_PASSWORD)).status_code == 200
        yield browser


def ensure_admin(settings: Settings) -> None:
    try:
        bootstrap_admin(
            settings.database_url,
            settings.schema,
            username=ADMIN_USER,
            password=ADMIN_PASSWORD,
        )
    except ConflictError as exc:
        if "已初始化" not in str(exc):
            raise


@pytest.fixture
def client(kb_settings: Settings, worker: InlineWorker) -> Iterator[BrowserClient]:
    ensure_admin(kb_settings)
    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _settings: FakeEmbedder(),
    )
    with TestClient(app) as inner:
        browser = BrowserClient(inner)
        assert browser.login(ADMIN_USER, ADMIN_PASSWORD).status_code == 200
        yield browser
