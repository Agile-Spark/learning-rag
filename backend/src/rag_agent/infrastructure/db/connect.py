"""PostgreSQL 连接。DATABASE_URL 必须由调用方传入。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool


def connect(database_url: str) -> psycopg.Connection:
    conn = psycopg.connect(database_url)
    register_vector(conn)
    return conn


def open_db_pool(database_url: str, *, max_size: int = 10, timeout: float = 10.0) -> ConnectionPool:
    return ConnectionPool(
        conninfo=database_url,
        min_size=0,
        max_size=max_size,
        timeout=timeout,
        configure=register_vector,
        open=True,
    )


@contextmanager
def borrow_connection(
    database_url: str, pool: ConnectionPool | None = None
) -> Iterator[psycopg.Connection]:
    if pool is None:
        with connect(database_url) as conn:
            yield conn
    else:
        with pool.connection() as conn:
            yield conn
