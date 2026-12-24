"""账号管理事务锁。"""

from __future__ import annotations

from psycopg import Connection

from rag_agent.infrastructure.db.migrate import advisory_key
from rag_agent.infrastructure.schema_bind import validate_schema_name


def lock_accounts(conn: Connection, schema: str) -> None:
    validate_schema_name(schema)
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (advisory_key("accounts", schema),))
