"""users / auth_sessions / account_audit 的 SQL 访问。"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection, sql
from psycopg.rows import dict_row

from rag_agent.infrastructure.schema_bind import validate_schema_name


class IdentityStore:
    def __init__(self, conn: Connection, schema: str) -> None:
        self.conn = conn
        self.schema = validate_schema_name(schema)
        self._ident = sql.Identifier(self.schema)

    def _sql(self, template: str) -> sql.Composed:
        return sql.SQL(template).format(self._ident)

    def user_count(self) -> int:
        row = self.conn.execute(self._sql("SELECT COUNT(*) FROM {}.users")).fetchone()
        return int(row[0]) if row else 0

    def enabled_admin_count(self) -> int:
        row = self.conn.execute(
            self._sql("SELECT COUNT(*) FROM {}.users WHERE role = 'admin' AND enabled")
        ).fetchone()
        return int(row[0]) if row else 0

    def get_user(self, user_id: UUID) -> dict[str, Any] | None:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(self._sql("SELECT * FROM {}.users WHERE id = %s"), (user_id,))
            return cur.fetchone()

    def get_user_for_update(self, user_id: UUID) -> dict[str, Any] | None:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(self._sql("SELECT * FROM {}.users WHERE id = %s FOR UPDATE"), (user_id,))
            return cur.fetchone()

    def get_user_by_key(self, username_key: str) -> dict[str, Any] | None:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                self._sql("SELECT * FROM {}.users WHERE username_key = %s"), (username_key,)
            )
            return cur.fetchone()

    def get_user_by_key_for_update(self, username_key: str) -> dict[str, Any] | None:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                self._sql("SELECT * FROM {}.users WHERE username_key = %s FOR UPDATE"),
                (username_key,),
            )
            return cur.fetchone()

    def insert_user(
        self,
        *,
        user_id: UUID,
        username: str,
        username_key: str,
        password_hash: str,
        role: str,
        now: datetime,
    ) -> None:
        self.conn.execute(
            self._sql(
                """
                INSERT INTO {}.users
                    (id, username, username_key, password_hash, role, enabled,
                     created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, TRUE, %s, %s)
                """
            ),
            (user_id, username, username_key, password_hash, role, now, now),
        )

    def list_users(self, *, limit: int, offset: int) -> tuple[list[dict[str, Any]], int]:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(self._sql("SELECT COUNT(*) AS n FROM {}.users"))
            total = int(cur.fetchone()["n"])
            cur.execute(
                self._sql(
                    """
                    SELECT id, username, role, enabled, created_at, updated_at
                    FROM {}.users
                    ORDER BY created_at ASC, username_key ASC
                    LIMIT %s OFFSET %s
                    """
                ),
                (limit, offset),
            )
            return list(cur.fetchall()), total

    def update_user(
        self,
        user_id: UUID,
        *,
        enabled: bool | None = None,
        role: str | None = None,
        password_hash: str | None = None,
        now: datetime,
    ) -> None:
        sets = ["updated_at = %s"]
        values: list[Any] = [now]
        if enabled is not None:
            sets.append("enabled = %s")
            values.append(enabled)
        if role is not None:
            sets.append("role = %s")
            values.append(role)
        if password_hash is not None:
            sets.append("password_hash = %s")
            values.append(password_hash)
        values.append(user_id)
        self.conn.execute(
            self._sql(f"UPDATE {{}}.users SET {', '.join(sets)} WHERE id = %s"),
            values,
        )

    def insert_auth_session(
        self,
        *,
        token_digest: str,
        user_id: UUID,
        csrf_token: str,
        created_at: datetime,
        expires_at: datetime,
    ) -> None:
        self.conn.execute(
            self._sql(
                """
                INSERT INTO {}.auth_sessions
                    (token_digest, user_id, csrf_token, created_at, last_seen_at, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                """
            ),
            (token_digest, user_id, csrf_token, created_at, created_at, expires_at),
        )

    def get_auth_session(self, token_digest: str) -> dict[str, Any] | None:
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                sql.SQL(
                    """
                    SELECT s.token_digest, s.user_id, s.csrf_token, s.created_at, s.last_seen_at,
                           s.expires_at, s.revoked_at, u.username, u.role, u.enabled,
                           u.password_hash
                    FROM {}.auth_sessions s
                    JOIN {}.users u ON u.id = s.user_id
                    WHERE s.token_digest = %s
                    """
                ).format(self._ident, self._ident),
                (token_digest,),
            )
            return cur.fetchone()

    def touch_auth_session(self, token_digest: str, now: datetime) -> None:
        self.conn.execute(
            self._sql("UPDATE {}.auth_sessions SET last_seen_at = %s WHERE token_digest = %s"),
            (now, token_digest),
        )

    def revoke_auth_session(self, token_digest: str, now: datetime) -> None:
        self.conn.execute(
            self._sql(
                """
                UPDATE {}.auth_sessions
                SET revoked_at = COALESCE(revoked_at, %s)
                WHERE token_digest = %s
                """
            ),
            (now, token_digest),
        )

    def revoke_user_sessions(self, user_id: UUID, now: datetime) -> None:
        self.conn.execute(
            self._sql(
                """
                UPDATE {}.auth_sessions
                SET revoked_at = COALESCE(revoked_at, %s)
                WHERE user_id = %s AND revoked_at IS NULL
                """
            ),
            (now, user_id),
        )

    def audit(
        self,
        *,
        actor_id: UUID | None,
        target_id: UUID | None,
        action: str,
        result: str,
        request_id: str | None,
        now: datetime,
    ) -> None:
        self.conn.execute(
            self._sql(
                """
                INSERT INTO {}.account_audit
                    (actor_id, target_id, action, result, request_id, created_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                """
            ),
            (actor_id, target_id, action, result, request_id, now),
        )
