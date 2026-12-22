from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from llama_index.vector_stores.postgres import PGVectorStore
from tests.support.fake_embedder import FakeEmbedder

from api.admin.app import create_app
from rag_agent.config import Settings
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.migrate import migrate
from rag_agent.infrastructure.db.schema import drop_schema, vector_extension_installed
from rag_agent.infrastructure.storage import LocalStorage
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.knowledge.jobs import run_worker
from rag_agent.rag.adapters.vector_store import build_vector_store, close_vector_store

TOKEN = "test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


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
        admin_token=TOKEN,
        kb_description="测试描述",
        company_id="T01",
        max_upload_mb=1,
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


@pytest.fixture
def client(kb_settings: Settings, worker: InlineWorker) -> Iterator[TestClient]:
    app = create_app(
        kb_settings,
        spawn_worker=worker,
        embedder_factory=lambda _settings: FakeEmbedder(),
    )
    with TestClient(app, headers=AUTH) as test_client:
        yield test_client
