"""schema 与扩展的只读检查，以及测试清理用的 drop_schema。不执行 CREATE EXTENSION。"""

from __future__ import annotations

from psycopg import Connection, sql

from rag_agent.infrastructure.schema_bind import validate_schema_name


class SchemaError(Exception):
    """建表或扩展检查失败。"""


def vector_extension_installed(conn: Connection) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        return cur.fetchone() is not None


def require_vector_extension(conn: Connection) -> None:
    if not vector_extension_installed(conn):
        raise SchemaError(
            "当前数据库未安装 vector 扩展（pgvector）。程序不会创建该扩展，"
            "请由管理员在建库时执行 CREATE EXTENSION vector。"
        )


def schema_exists(conn: Connection, schema: str) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
        return cur.fetchone() is not None


def table_exists(conn: Connection, schema: str, table: str) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = %s AND table_name = %s",
            (schema, table),
        )
        return cur.fetchone() is not None


def drop_schema(conn: Connection, schema: str) -> None:
    """仅供测试清理临时 schema 使用。"""
    validate_schema_name(schema)
    with conn.cursor() as cur:
        cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
    conn.commit()
