from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest

from rag_ingest.db.connect import connect
from rag_ingest.db.schema import drop_schema, init_schema, vector_extension_installed
from rag_ingest.store.pgvector import PgVectorStore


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
        init_schema(conn, schema)
        yield schema
    finally:
        drop_schema(conn, schema)
        conn.close()


@pytest.fixture
def store(database_url: str, temp_schema: str) -> Iterator[PgVectorStore]:
    conn = connect(database_url)
    try:
        yield PgVectorStore(conn, temp_schema, model_name="fake", dim=1024, backend="fake")
    finally:
        conn.close()
