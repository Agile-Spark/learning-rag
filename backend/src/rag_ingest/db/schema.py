"""幂等建表。只检查 vector 扩展，不执行 CREATE EXTENSION。"""

from __future__ import annotations

from psycopg import Connection, sql

from rag_ingest.config import EMBEDDING_DIM, ConfigError
from rag_ingest.schema_bind import validate_schema_name


class SchemaError(Exception):
    """建表或扩展检查失败。"""


def vector_extension_installed(conn: Connection) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        return cur.fetchone() is not None


def require_vector_extension(conn: Connection) -> None:
    if not vector_extension_installed(conn):
        raise SchemaError(
            "当前数据库未安装 vector 扩展。init-db 不会创建该扩展，请先由管理员安装。"
        )


def init_schema(conn: Connection, schema: str) -> None:
    validate_schema_name(schema)
    require_vector_extension(conn)
    ident = sql.Identifier(schema)
    statements = [
        sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(ident),
        sql.SQL(
            """
            CREATE TABLE IF NOT EXISTS {}.documents (
                doc_id TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                source_root TEXT NOT NULL,
                content_sha256 TEXT NOT NULL,
                kind TEXT NOT NULL,
                doc_key TEXT NOT NULL,
                title TEXT NOT NULL,
                version_date TEXT NOT NULL,
                status TEXT NOT NULL,
                embedding_model TEXT NOT NULL,
                embedding_dim INTEGER NOT NULL,
                ocr_needed BOOLEAN NOT NULL DEFAULT FALSE,
                error TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb
            )
            """
        ).format(ident),
        sql.SQL(
            """
            CREATE TABLE IF NOT EXISTS {}.chunks (
                chunk_id TEXT PRIMARY KEY,
                doc_id TEXT NOT NULL REFERENCES {}.documents(doc_id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                text TEXT NOT NULL,
                metadata JSONB NOT NULL,
                embedding vector({dim}) NOT NULL,
                UNIQUE (doc_id, chunk_index)
            )
            """
        ).format(ident, ident, dim=sql.SQL(str(EMBEDDING_DIM))),
        sql.SQL("CREATE INDEX IF NOT EXISTS {} ON {}.chunks (doc_id)").format(
            sql.Identifier(f"{schema}_chunks_doc_id_idx"),
            ident,
        ),
        sql.SQL(
            "CREATE INDEX IF NOT EXISTS {} ON {}.chunks USING hnsw (embedding vector_cosine_ops)"
        ).format(
            sql.Identifier(f"{schema}_chunks_embedding_hnsw_idx"),
            ident,
        ),
    ]
    with conn.cursor() as cur:
        for statement in statements:
            cur.execute(statement)
    conn.commit()


def drop_schema(conn: Connection, schema: str) -> None:
    validate_schema_name(schema)
    with conn.cursor() as cur:
        cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
    conn.commit()


def schema_exists(conn: Connection, schema: str) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
        return cur.fetchone() is not None


def assert_not_real_schema(schema: str) -> None:
    if schema == "ingest_bge_m3_1024":
        raise ConfigError("禁止操作 ingest_bge_m3_1024。")
