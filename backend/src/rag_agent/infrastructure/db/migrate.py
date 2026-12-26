"""应用启动时执行的版本化幂等迁移（库内 DDL）。

- 数据库本身与 vector 扩展由人预先准备，这里只检查，不创建。
- 迁移在一个事务里完成，并持有事务级 advisory lock，API 与 worker 同时启动也只会串行执行。
- 已执行的版本记录在 {schema}.schema_migrations。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable

from psycopg import Connection, Cursor, sql

from rag_agent.config import EMBEDDING_DIM
from rag_agent.infrastructure.db.schema import SchemaError, require_vector_extension, table_exists
from rag_agent.infrastructure.schema_bind import validate_schema_name

STATUSES = ("pending", "queued", "processing", "ok", "failed")


def advisory_key(*parts: str) -> int:
    """由字符串稳定推导 PostgreSQL advisory lock 使用的 bigint。"""
    digest = hashlib.sha256(":".join(parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _v1_documents_and_chunks(cur: Cursor, schema: str) -> None:
    ident = sql.Identifier(schema)
    status_list = sql.SQL(", ").join(sql.Literal(item) for item in STATUSES)
    cur.execute(
        sql.SQL(
            """
            CREATE TABLE {}.documents (
                doc_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                original_name TEXT NOT NULL,
                storage_key TEXT NOT NULL,
                size BIGINT NOT NULL,
                content_sha256 TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL CHECK (status IN ({})),
                error TEXT,
                ocr_needed BOOLEAN NOT NULL DEFAULT FALSE,
                embedding_model TEXT,
                embedding_dim INTEGER,
                splitter TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                processed_at TIMESTAMPTZ
            )
            """
        ).format(ident, status_list)
    )
    cur.execute(
        sql.SQL("CREATE INDEX {} ON {}.documents (status)").format(
            sql.Identifier(f"{schema}_documents_status_idx"), ident
        )
    )
    cur.execute(
        sql.SQL(
            """
            CREATE TABLE {}.chunks (
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL REFERENCES {}.documents(doc_id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                text TEXT NOT NULL,
                metadata JSONB NOT NULL,
                embedding vector({}) NOT NULL,
                UNIQUE (doc_id, chunk_index)
            )
            """
        ).format(ident, ident, sql.SQL(str(EMBEDDING_DIM)))
    )
    cur.execute(
        sql.SQL("CREATE INDEX {} ON {}.chunks (doc_id)").format(
            sql.Identifier(f"{schema}_chunks_doc_id_idx"), ident
        )
    )
    cur.execute(
        sql.SQL("CREATE INDEX {} ON {}.chunks USING hnsw (embedding vector_cosine_ops)").format(
            sql.Identifier(f"{schema}_chunks_embedding_hnsw_idx"), ident
        )
    )


def _v2_llamaindex_vector_table(cur: Cursor, schema: str) -> None:
    """向量表改由 LlamaIndex PGVectorStore 管理（data_chunks，首次使用时自动建）。

    旧 chunks 表直接删除，文档全部回到 pending，由管理后台重新处理入库。
    documents.chunk_count 由 worker 在入库成功后写入，列表与统计不再去数向量表。
    """
    ident = sql.Identifier(schema)
    cur.execute(sql.SQL("DROP TABLE IF EXISTS {}.chunks").format(ident))
    cur.execute(
        sql.SQL(
            "ALTER TABLE {}.documents ADD COLUMN chunk_count INTEGER NOT NULL DEFAULT 0"
        ).format(ident)
    )
    cur.execute(
        sql.SQL(
            "UPDATE {}.documents SET status = 'pending', error = NULL, ocr_needed = FALSE, "
            "embedding_model = NULL, embedding_dim = NULL, splitter = NULL, "
            "processed_at = NULL, updated_at = NOW()"
        ).format(ident)
    )


def _v3_agent_traces(cur: Cursor, schema: str) -> None:
    """Agent 每次请求的执行轨迹：各节点耗时与摘要，供排查与评估。"""
    ident = sql.Identifier(schema)
    cur.execute(
        sql.SQL(
            """
            CREATE TABLE {}.agent_traces (
                trace_id TEXT PRIMARY KEY,
                request_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                question TEXT NOT NULL,
                intent TEXT,
                status TEXT NOT NULL CHECK (status IN ('ok', 'error')),
                answer TEXT,
                error TEXT,
                steps JSONB NOT NULL,
                latency_ms INTEGER NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        ).format(ident)
    )
    cur.execute(
        sql.SQL("CREATE INDEX {} ON {}.agent_traces (session_id, created_at)").format(
            sql.Identifier(f"{schema}_agent_traces_session_idx"), ident
        )
    )


def _v4_identity_and_chat_sessions(cur: Cursor, schema: str) -> None:
    """个人账号、登录会话与问答会话归属。不改写旧轨迹、检查点或文档。"""
    ident = sql.Identifier(schema)
    cur.execute(
        sql.SQL(
            """
            CREATE TABLE {}.users (
                id UUID PRIMARY KEY,
                username TEXT NOT NULL,
                username_key TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('employee', 'admin')),
                enabled BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                CONSTRAINT {username_key_unique} UNIQUE (username_key),
                CONSTRAINT {username_key_nonempty} CHECK (username_key <> '')
            )
            """
        ).format(
            ident,
            username_key_unique=sql.Identifier(f"{schema}_users_username_key"),
            username_key_nonempty=sql.Identifier(f"{schema}_users_username_key_nonempty"),
        )
    )

    cur.execute(
        sql.SQL(
            """
            CREATE TABLE {}.auth_sessions (
                token_digest TEXT PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES {}.users(id),
                csrf_token TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                expires_at TIMESTAMPTZ NOT NULL,
                revoked_at TIMESTAMPTZ
            )
            """
        ).format(ident, ident)
    )
    cur.execute(
        sql.SQL("CREATE INDEX {} ON {}.auth_sessions (user_id, revoked_at)").format(
            sql.Identifier(f"{schema}_auth_sessions_user_idx"), ident
        )
    )
    cur.execute(
        sql.SQL("CREATE INDEX {} ON {}.auth_sessions (expires_at)").format(
            sql.Identifier(f"{schema}_auth_sessions_expires_idx"), ident
        )
    )
    cur.execute(
        sql.SQL(
            """
            CREATE TABLE {}.chat_sessions (
                session_id TEXT PRIMARY KEY,
                owner_id UUID NOT NULL REFERENCES {}.users(id),
                title TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL CHECK (
                    state IN ('running', 'ready', 'deleting', 'deleted')
                ),
                active_request_id TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                CONSTRAINT {running_lock} CHECK (
                    (state = 'running' AND active_request_id IS NOT NULL)
                    OR (state <> 'running' AND active_request_id IS NULL)
                )
            )
            """
        ).format(
            ident,
            ident,
            running_lock=sql.Identifier(f"{schema}_chat_sessions_running_lock"),
        )
    )
    cur.execute(
        sql.SQL(
            "CREATE INDEX {} ON {}.chat_sessions (owner_id, updated_at DESC, session_id DESC)"
        ).format(sql.Identifier(f"{schema}_chat_sessions_owner_idx"), ident)
    )
    cur.execute(
        sql.SQL(
            """
            CREATE TABLE {}.account_audit (
                id BIGSERIAL PRIMARY KEY,
                actor_id UUID,
                target_id UUID,
                action TEXT NOT NULL,
                result TEXT NOT NULL,
                request_id TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        ).format(ident)
    )
    cur.execute(
        sql.SQL("CREATE INDEX {} ON {}.agent_traces (session_id, user_id)").format(
            sql.Identifier(f"{schema}_agent_traces_owner_idx"), ident
        )
    )


def _v5_chat_session_lease(cur: Cursor, schema: str) -> None:
    ident = sql.Identifier(schema)
    cur.execute(
        sql.SQL("ALTER TABLE {}.chat_sessions ADD COLUMN lease_expires_at TIMESTAMPTZ NULL").format(
            ident
        )
    )
    cur.execute(
        sql.SQL(
            "CREATE INDEX {} ON {}.chat_sessions (lease_expires_at) WHERE state = 'running'"
        ).format(sql.Identifier(f"{schema}_chat_sessions_running_lease_idx"), ident)
    )


def _v6_agent_traces_cancelled_status(cur: Cursor, schema: str) -> None:
    ident = sql.Identifier(schema)
    cur.execute(
        """
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(c.conkey)
        WHERE n.nspname = %s AND t.relname = 'agent_traces'
          AND c.contype = 'c' AND a.attname = 'status'
        """,
        (schema,),
    )
    for (name,) in cur.fetchall():
        cur.execute(
            sql.SQL("ALTER TABLE {}.agent_traces DROP CONSTRAINT {}").format(
                ident, sql.Identifier(name)
            )
        )
    cur.execute(
        sql.SQL(
            "ALTER TABLE {}.agent_traces ADD CONSTRAINT {} "
            "CHECK (status IN ('ok', 'error', 'cancelled'))"
        ).format(ident, sql.Identifier(f"{schema}_agent_traces_status_check"))
    )


# (版本号, 说明, 执行函数)。只追加，不修改已发布的版本。
MIGRATIONS: list[tuple[int, str, Callable[[Cursor, str], None]]] = [
    (1, "documents 与 chunks", _v1_documents_and_chunks),
    (2, "向量表交给 LlamaIndex，documents 增加 chunk_count", _v2_llamaindex_vector_table),
    (3, "agent_traces：Agent 执行轨迹", _v3_agent_traces),
    (4, "users、auth_sessions、chat_sessions 与账号审计", _v4_identity_and_chat_sessions),
    (5, "chat_sessions 会话租约", _v5_chat_session_lease),
    (6, "agent_traces 支持 cancelled 状态", _v6_agent_traces_cancelled_status),
]


def migrate(conn: Connection, schema: str) -> list[int]:
    """执行未执行的迁移，返回本次新执行的版本号。可重复调用。"""
    validate_schema_name(schema)
    require_vector_extension(conn)
    ident = sql.Identifier(schema)
    applied_now: list[int] = []
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (advisory_key("migrate", schema),))
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(ident))
            has_log = table_exists(conn, schema, "schema_migrations")
            if not has_log and table_exists(conn, schema, "documents"):
                raise SchemaError(
                    f"{schema} 中存在旧版结构（没有 schema_migrations 记录）。"
                    "请先清理该 schema 后再启动，数据通过后台重建。"
                )
            cur.execute(
                sql.SQL(
                    "CREATE TABLE IF NOT EXISTS {}.schema_migrations ("
                    "version INTEGER PRIMARY KEY, "
                    "description TEXT NOT NULL, "
                    "applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
                ).format(ident)
            )
            cur.execute(sql.SQL("SELECT version FROM {}.schema_migrations").format(ident))
            done = {row[0] for row in cur.fetchall()}
            for version, description, run in MIGRATIONS:
                if version in done:
                    continue
                run(cur, schema)
                cur.execute(
                    sql.SQL(
                        "INSERT INTO {}.schema_migrations (version, description) VALUES (%s, %s)"
                    ).format(ident),
                    (version, description),
                )
                applied_now.append(version)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return applied_now
