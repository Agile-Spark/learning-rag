from __future__ import annotations

import threading
import uuid

import pytest
from psycopg import errors

from rag_agent.identity.bootstrap import bootstrap_admin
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


def test_v5_migrates_existing_running_v4_session(database_url, monkeypatch) -> None:
    schema = f"ingest_test_{uuid.uuid4().hex[:12]}"
    table = f'"{schema}".chat_sessions'
    constraint_name = f"{schema}_chat_sessions_running_lock"
    session_id, request_id = uuid.uuid4().hex, uuid.uuid4().hex
    constraint_sql = (
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid = %s::regclass AND conname = %s"
    )
    conn = connect(database_url)
    try:
        with monkeypatch.context() as patch:
            patch.setattr("rag_agent.infrastructure.db.migrate.MIGRATIONS", MIGRATIONS[:4])
            assert migrate(conn, schema) == [1, 2, 3, 4]
        owner_id = bootstrap_admin(database_url, schema, username="admin", password="password12")
        before = conn.execute(
            f"INSERT INTO {table} (session_id, owner_id, title, state, active_request_id) "
            "VALUES (%s, %s, '旧会话', 'running', %s) RETURNING *",
            (session_id, owner_id, request_id),
        ).fetchone()
        constraint_before = conn.execute(constraint_sql, (table, constraint_name)).fetchone()
        conn.commit()

        with monkeypatch.context() as patch:
            patch.setattr("rag_agent.infrastructure.db.migrate.MIGRATIONS", MIGRATIONS[:5])
            assert migrate(conn, schema) == [5]
            assert migrate(conn, schema) == []
        assert conn.execute(
            f'SELECT version FROM "{schema}".schema_migrations ORDER BY version'
        ).fetchall() == [(1,), (2,), (3,), (4,), (5,)]
        assert conn.execute(
            "SELECT data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = 'chat_sessions' "
            "AND column_name = 'lease_expires_at'",
            (schema,),
        ).fetchone() == ("timestamp with time zone", "YES")
        index = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname = %s AND indexname = %s",
            (schema, f"{schema}_chat_sessions_running_lease_idx"),
        ).fetchone()
        assert index is not None
        assert "(lease_expires_at) WHERE (state = 'running'::text)" in index[0]
        assert constraint_before is not None
        assert (
            conn.execute(constraint_sql, (table, constraint_name)).fetchone() == constraint_before
        )
        assert conn.execute(f"SELECT * FROM {table}").fetchone() == (*before, None)
        with pytest.raises(errors.CheckViolation) as exc:
            conn.execute(f"UPDATE {table} SET active_request_id = NULL")
        assert exc.value.diag.constraint_name == constraint_name
        conn.rollback()
    finally:
        drop_schema(conn, schema)
        conn.close()


def test_v6_upgrades_existing_v5_trace_constraint(database_url, monkeypatch) -> None:
    schema = f"ingest_test_{uuid.uuid4().hex[:12]}"
    insert = (
        f'INSERT INTO "{schema}".agent_traces '
        "(trace_id, request_id, session_id, user_id, question, status, steps, latency_ms) "
        "VALUES (%s, 'request', 'session', 'user', 'test', %s, '[]'::jsonb, 0)"
    )
    with connect(database_url) as conn:
        try:
            with monkeypatch.context() as patch:
                patch.setattr("rag_agent.infrastructure.db.migrate.MIGRATIONS", MIGRATIONS[:5])
                assert migrate(conn, schema) == [1, 2, 3, 4, 5]

            conn.execute(insert, ("before-ok", "ok"))
            conn.execute(insert, ("before-error", "error"))
            with pytest.raises(errors.CheckViolation), conn.transaction():
                conn.execute(insert, ("before-cancelled", "cancelled"))
            conn.commit()

            assert migrate(conn, schema) == [6]
            assert migrate(conn, schema) == []
            assert conn.execute(
                f'SELECT version FROM "{schema}".schema_migrations ORDER BY version'
            ).fetchall() == [(1,), (2,), (3,), (4,), (5,), (6,)]
            for status in ("ok", "error", "cancelled"):
                conn.execute(insert, (f"after-{status}", status))
            with pytest.raises(errors.CheckViolation), conn.transaction():
                conn.execute(insert, ("after-invalid", "unknown"))
            assert conn.execute(
                f'SELECT trace_id, status FROM "{schema}".agent_traces ORDER BY trace_id'
            ).fetchall() == [
                ("after-cancelled", "cancelled"),
                ("after-error", "error"),
                ("after-ok", "ok"),
                ("before-error", "error"),
                ("before-ok", "ok"),
            ]
        finally:
            drop_schema(conn, schema)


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
