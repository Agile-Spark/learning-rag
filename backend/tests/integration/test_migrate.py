from __future__ import annotations

import threading
import uuid

import pytest

from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.migrate import MIGRATIONS, migrate
from rag_agent.infrastructure.db.schema import SchemaError, drop_schema, schema_exists, table_exists

pytestmark = pytest.mark.integration


def test_migrate_idempotent(database_url: str, temp_schema: str) -> None:
    conn = connect(database_url)
    try:
        assert migrate(conn, temp_schema) == []
        assert migrate(conn, temp_schema) == []
        assert table_exists(conn, temp_schema, "documents")
        assert table_exists(conn, temp_schema, "users")
        assert table_exists(conn, temp_schema, "auth_sessions")
        assert table_exists(conn, temp_schema, "chat_sessions")
        assert not table_exists(conn, temp_schema, "chunks")  # 向量表由 LlamaIndex 管理
        with conn.cursor() as cur:
            cur.execute(f'SELECT version FROM "{temp_schema}".schema_migrations ORDER BY version')
            assert [row[0] for row in cur.fetchall()] == [m[0] for m in MIGRATIONS]
            cur.execute("SELECT COUNT(*) FROM pg_extension WHERE extname = 'vector'")
            assert cur.fetchone()[0] == 1
    finally:
        conn.close()


def test_migrate_concurrent_start(database_url: str) -> None:
    schema = f"ingest_test_{uuid.uuid4().hex[:12]}"
    errors: list[Exception] = []
    results: list[list[int]] = []

    def run() -> None:
        conn = connect(database_url)
        try:
            results.append(migrate(conn, schema))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    cleanup = connect(database_url)
    try:
        assert not errors
        assert sorted(len(r) for r in results) == [0, 0, 0, len(MIGRATIONS)]
        assert schema_exists(cleanup, schema)
    finally:
        drop_schema(cleanup, schema)
        cleanup.close()


def test_legacy_structure_is_rejected(database_url: str) -> None:
    schema = f"ingest_test_{uuid.uuid4().hex[:12]}"
    conn = connect(database_url)
    try:
        with conn.cursor() as cur:
            cur.execute(f'CREATE SCHEMA "{schema}"')
            cur.execute(f'CREATE TABLE "{schema}".documents (doc_id TEXT)')
        conn.commit()
        with pytest.raises(SchemaError, match="旧版结构"):
            migrate(conn, schema)
    finally:
        drop_schema(conn, schema)
        conn.close()


def test_missing_vector_extension_is_reported(database_url: str, monkeypatch) -> None:
    monkeypatch.setattr(
        "rag_agent.infrastructure.db.migrate.require_vector_extension", _raise_missing
    )
    conn = connect(database_url)
    try:
        with pytest.raises(SchemaError, match="vector"):
            migrate(conn, f"ingest_test_{uuid.uuid4().hex[:12]}")
    finally:
        conn.close()


def _raise_missing(_conn) -> None:
    raise SchemaError("当前数据库未安装 vector 扩展")
