"""PostgreSQL 连接。DATABASE_URL 必须由调用方传入。"""

from __future__ import annotations

import psycopg
from pgvector.psycopg import register_vector


def connect(database_url: str) -> psycopg.Connection:
    conn = psycopg.connect(database_url)
    register_vector(conn)
    return conn
