"""问答会话归属、占用与删除状态机。"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from psycopg import Connection, Error, sql, waiting
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from rag_agent.agent.authorized import (
    AuthorizedChat,
    new_personal_session_id,
    new_request_id,
    personal_thread_id,
    title_from_question,
)
from rag_agent.agent.checkpoints import adelete_thread
from rag_agent.config.settings import (
    DEFAULT_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS,
    DEFAULT_CHAT_SESSION_LEASE_MAX_SECONDS,
    DEFAULT_CHAT_SESSION_LEASE_TTL_SECONDS,
)
from rag_agent.identity.errors import ConflictError, NotFoundError
from rag_agent.infrastructure.db.connect import borrow_connection
from rag_agent.infrastructure.schema_bind import validate_schema_name
from rag_agent.observability.traces import TraceStore

VISIBLE_STATES = ("running", "ready")
logger = logging.getLogger(__name__)


class _LeaseConnection(Connection):
    """在心跳线程内轮询 libpq，避免从其他线程关闭连接。"""

    def wait(self, gen, interval=0.1, timeout=None):
        deadline = monotonic() + (3 if timeout is None else timeout)

        def interruptible():
            try:
                state = next(gen)
                while True:
                    if self.stop_event.is_set():
                        raise InterruptedError("会话租约心跳已停止")
                    if monotonic() >= deadline:
                        raise TimeoutError("等待会话租约数据库响应超时")
                    ready = yield state
                    if self.stop_event.is_set():
                        raise InterruptedError("会话租约心跳已停止")
                    state = gen.send(ready)
            except StopIteration as exc:
                return exc.value
            finally:
                gen.close()

        return waiting.wait_selector(interruptible(), self.pgconn.socket, interval=interval)


def connect_lease_db(database_url: str, *, stop_event: threading.Event) -> _LeaseConnection:
    conn = _LeaseConnection.connect(
        database_url, connect_timeout=3, options="-c statement_timeout=2000", autocommit=True
    )
    conn.stop_event = stop_event
    return conn


class LeaseKeeper:
    def __init__(
        self,
        database_url: str,
        schema: str,
        *,
        lease_ttl_seconds: int = DEFAULT_CHAT_SESSION_LEASE_TTL_SECONDS,
        heartbeat_interval_seconds: int = DEFAULT_CHAT_SESSION_HEARTBEAT_INTERVAL_SECONDS,
        lease_max_seconds: int = DEFAULT_CHAT_SESSION_LEASE_MAX_SECONDS,
    ) -> None:
        self._database_url = database_url
        self._schema = validate_schema_name(schema)
        self._ident = sql.Identifier(self._schema)
        self._ttl = lease_ttl_seconds
        self._interval = heartbeat_interval_seconds
        self._max = lease_max_seconds
        self._active: dict[tuple[str, str], tuple[float, datetime]] = {}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def register(self, session_id: str, request_id: str) -> None:
        with self._lock:
            self._active[(session_id, request_id)] = (
                time.monotonic() + self._max,
                datetime.now(UTC) + timedelta(seconds=self._max),
            )

    def unregister(self, session_id: str, request_id: str) -> None:
        with self._lock:
            self._active.pop((session_id, request_id), None)

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run, name="nexa-lease-keeper", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            if self._thread.is_alive():
                self._thread.join(timeout=7)
            if self._thread.is_alive():
                logger.warning("会话租约心跳线程未在超时前退出")
                return
            self._thread = None
        with self._lock:
            self._active.clear()

    def _run(self) -> None:
        while not self._stop_event.wait(self._interval):
            try:
                self._renew_active()
            except Exception:  # noqa: BLE001
                logger.warning("续租会话租约失败", exc_info=True)

    def _renew_active(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._active = {
                key: deadlines for key, deadlines in self._active.items() if deadlines[0] > now
            }
            active = list(self._active.items())
        if not active:
            return
        # 先锁行，再用数据库时钟复核硬期限，覆盖 SQL 发送与行锁等待。
        update = sql.SQL(
            """
            WITH locked AS MATERIALIZED (
                SELECT session_id FROM {0}.chat_sessions
                WHERE session_id = %s AND state = 'running' AND active_request_id = %s
                FOR UPDATE
            )
            UPDATE {0}.chat_sessions
            SET lease_expires_at = LEAST(clock_timestamp() + make_interval(secs => %s), %s)
            WHERE session_id = (SELECT session_id FROM locked WHERE clock_timestamp() < %s)
            """
        ).format(self._ident)
        conn = None
        try:
            for (session_id, request_id), (deadline, hard_deadline_at) in active:
                if self._stop_event.is_set():
                    break
                if conn is None or conn.closed:
                    conn = connect_lease_db(self._database_url, stop_event=self._stop_event)
                if self._stop_event.is_set():
                    break
                if time.monotonic() >= deadline:
                    self.unregister(session_id, request_id)
                    continue
                try:
                    conn.execute(
                        update,
                        (session_id, request_id, self._ttl, hard_deadline_at, hard_deadline_at),
                    )
                except InterruptedError:
                    break
                except TimeoutError:
                    conn.close()
                    logger.warning("续租会话租约失败", exc_info=True)
                except Error:
                    logger.warning("续租会话租约失败", exc_info=True)
        finally:
            if conn is not None:
                conn.close()


class ChatSessionService:
    def __init__(
        self,
        database_url: str,
        schema: str,
        *,
        lease_ttl_seconds: int = DEFAULT_CHAT_SESSION_LEASE_TTL_SECONDS,
        lease_keeper: LeaseKeeper | None = None,
        pool: ConnectionPool | None = None,
    ) -> None:
        self._database_url = database_url
        self._schema = validate_schema_name(schema)
        self._ident = sql.Identifier(self._schema)
        self._lease_ttl = lease_ttl_seconds
        self._lease_keeper = lease_keeper
        self._pool = pool

    def _lease_expired_sql(self) -> str:
        return "GREATEST(lease_expires_at, updated_at + make_interval(secs => %s)) < NOW()"

    def _sql(self, template: str) -> sql.Composed:
        return sql.SQL(template).format(self._ident)

    def begin(self, owner_id: UUID, question: str, session_id: str | None) -> AuthorizedChat:
        request_id = new_request_id()
        with borrow_connection(self._database_url, self._pool) as conn:
            if session_id is None:
                chat = self._create(conn, owner_id, question, request_id)
            else:
                chat = self._resume(conn, owner_id, session_id, request_id)
            conn.commit()
            if self._lease_keeper is not None:
                self._lease_keeper.register(chat.session_id, chat.request_id)
            return chat

    def _create(
        self, conn: Connection, owner_id: UUID, question: str, request_id: str
    ) -> AuthorizedChat:
        session_id = new_personal_session_id()
        conn.execute(
            self._sql(
                """
                INSERT INTO {}.chat_sessions
                    (session_id, owner_id, title, state, active_request_id, lease_expires_at)
                VALUES (%s, %s, %s, 'running', %s, NOW() + make_interval(secs => %s))
                """
            ),
            (session_id, owner_id, title_from_question(question), request_id, self._lease_ttl),
        )
        return AuthorizedChat(
            user_id=str(owner_id),
            session_id=session_id,
            thread_id=personal_thread_id(session_id),
            request_id=request_id,
            kind="personal",
            created=True,
        )

    def _resume(
        self, conn: Connection, owner_id: UUID, session_id: str, request_id: str
    ) -> AuthorizedChat:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                sql.SQL(
                    """
                    SELECT session_id, owner_id, state, active_request_id,
                           ({}) AS lease_expired
                    FROM {}.chat_sessions
                    WHERE session_id = %s
                    FOR UPDATE
                    """
                ).format(sql.SQL(self._lease_expired_sql()), self._ident),
                (self._lease_ttl, session_id),
            )
            row = cur.fetchone()
        if row is None or row["owner_id"] != owner_id or row["state"] not in VISIBLE_STATES:
            raise NotFoundError("会话不存在。")
        if row["state"] == "running" and not row["lease_expired"]:
            raise ConflictError("该会话正在生成回答，请稍后再试。")
        updated = conn.execute(
            self._sql(
                """
                UPDATE {}.chat_sessions
                SET state = 'running', active_request_id = %s,
                    lease_expires_at = statement_timestamp() + make_interval(secs => %s),
                    updated_at = statement_timestamp()
                WHERE session_id = %s AND owner_id = %s AND state = %s
                  AND active_request_id IS NOT DISTINCT FROM %s
                """
            ),
            (
                request_id,
                self._lease_ttl,
                session_id,
                owner_id,
                row["state"],
                row["active_request_id"],
            ),
        )
        if updated.rowcount != 1:
            raise ConflictError("该会话正在生成回答，请稍后再试。")
        return AuthorizedChat(
            user_id=str(owner_id),
            session_id=session_id,
            thread_id=personal_thread_id(session_id),
            request_id=request_id,
            kind="personal",
        )

    def authorize_read(self, owner_id: UUID, session_id: str) -> AuthorizedChat:
        row = self._visible_row(owner_id, session_id, include_expired=True)
        if row["state"] == "running" and not row.get("lease_expired"):
            raise ConflictError("该会话正在生成回答，请稍后再试。")
        if row["state"] == "running":
            with borrow_connection(self._database_url, self._pool) as conn:
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute(
                        sql.SQL(
                            "SELECT state, active_request_id, ({}) AS lease_expired "
                            "FROM {}.chat_sessions WHERE session_id = %s "
                            "AND owner_id = %s FOR UPDATE"
                        ).format(sql.SQL(self._lease_expired_sql()), self._ident),
                        (self._lease_ttl, session_id, owner_id),
                    )
                    locked = cur.fetchone()
                if locked is None or locked["state"] not in VISIBLE_STATES:
                    raise NotFoundError("会话不存在。")
                if locked["state"] == "running" and locked["lease_expired"]:
                    updated = conn.execute(
                        self._sql(
                            "UPDATE {}.chat_sessions SET state = 'ready', "
                            "active_request_id = NULL, "
                            "lease_expires_at = NULL WHERE session_id = %s AND owner_id = %s "
                            "AND state = 'running' AND active_request_id = %s"
                        ),
                        (session_id, owner_id, locked["active_request_id"]),
                    )
                    if updated.rowcount != 1:
                        raise ConflictError("该会话正在生成回答，请稍后再试。")
                    conn.commit()
                elif locked["state"] == "running":
                    raise ConflictError("该会话正在生成回答，请稍后再试。")
        return self._authorized_from_row(owner_id, session_id)

    def authorize_usage(self, owner_id: UUID, session_id: str) -> AuthorizedChat:
        self._visible_row(owner_id, session_id)
        return self._authorized_from_row(owner_id, session_id)

    def _authorized_from_row(self, owner_id: UUID, session_id: str) -> AuthorizedChat:
        return AuthorizedChat(
            user_id=str(owner_id),
            session_id=session_id,
            thread_id=personal_thread_id(session_id),
            request_id="",
            kind="personal",
        )

    def require_visible(self, owner_id: UUID, session_id: str) -> dict[str, Any]:
        return self._visible_row(owner_id, session_id)

    def _visible_row(
        self, owner_id: UUID, session_id: str, *, include_expired: bool = False
    ) -> dict[str, Any]:
        with borrow_connection(self._database_url, self._pool) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        SELECT session_id, owner_id, title, state, active_request_id,
                               created_at, updated_at, ({}) AS lease_expired
                        FROM {}.chat_sessions
                        WHERE session_id = %s
                        """
                    ).format(sql.SQL(self._lease_expired_sql()), self._ident),
                    (self._lease_ttl, session_id),
                )
                row = cur.fetchone()
        if row is None or row["owner_id"] != owner_id or row["state"] not in VISIBLE_STATES:
            raise NotFoundError("会话不存在。")
        return row

    def release(
        self, chat: AuthorizedChat, *, started: bool, unregister_lease: bool = True
    ) -> bool:
        if chat.is_evaluation:
            return True
        hide_unstarted_create = chat.created and not started
        state = "deleted" if hide_unstarted_create else "ready"
        try:
            with ExitStack() as stack:
                try:
                    conn = stack.enter_context(borrow_connection(self._database_url, self._pool))
                except PoolTimeout:
                    conn = stack.enter_context(borrow_connection(self._database_url, self._pool))
                updated = conn.execute(
                    self._sql(
                        """
                        UPDATE {}.chat_sessions
                        SET state = %s, active_request_id = NULL,
                            lease_expires_at = NULL, updated_at = NOW(),
                            title = CASE WHEN %s THEN '' ELSE title END
                        WHERE session_id = %s AND owner_id = %s
                          AND state = 'running' AND active_request_id = %s
                        """
                    ),
                    (
                        state,
                        hide_unstarted_create,
                        chat.session_id,
                        UUID(chat.user_id),
                        chat.request_id,
                    ),
                )
                conn.commit()
                return updated.rowcount == 1
        finally:
            if unregister_lease and self._lease_keeper is not None:
                self._lease_keeper.unregister(chat.session_id, chat.request_id)

    def begin_delete(self, owner_id: UUID, session_id: str) -> AuthorizedChat:
        with borrow_connection(self._database_url, self._pool) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    sql.SQL(
                        """
                        SELECT session_id, owner_id, state, active_request_id,
                               ({}) AS lease_expired
                        FROM {}.chat_sessions
                        WHERE session_id = %s
                        FOR UPDATE
                        """
                    ).format(sql.SQL(self._lease_expired_sql()), self._ident),
                    (self._lease_ttl, session_id),
                )
                row = cur.fetchone()
            if (
                row is None
                or row["owner_id"] != owner_id
                or row["state"] not in (*VISIBLE_STATES, "deleting")
            ):
                raise NotFoundError("会话不存在。")
            if row["state"] == "running" and not row["lease_expired"]:
                raise ConflictError("该会话正在生成回答，请稍后再试。")
            updated = conn.execute(
                self._sql(
                    """
                    UPDATE {}.chat_sessions
                    SET state = 'deleting', active_request_id = NULL,
                        lease_expires_at = NULL, title = '', updated_at = NOW()
                    WHERE session_id = %s AND owner_id = %s AND state = %s
                      AND active_request_id IS NOT DISTINCT FROM %s
                    """
                ),
                (session_id, owner_id, row["state"], row["active_request_id"]),
            )
            if updated.rowcount != 1:
                raise ConflictError("该会话正在生成回答，请稍后再试。")
            conn.commit()
        return AuthorizedChat(
            user_id=str(owner_id),
            session_id=session_id,
            thread_id=personal_thread_id(session_id),
            request_id="",
            kind="personal",
        )

    async def afinish_delete(
        self,
        chat: AuthorizedChat,
        checkpointer: BaseCheckpointSaver,
        traces: TraceStore,
        *,
        executor: ThreadPoolExecutor | None = None,
    ) -> None:
        await adelete_thread(checkpointer, chat.thread_id)

        def finish() -> None:
            traces.delete_owned_session(chat.session_id, chat.user_id)
            self.mark_deleted(chat)

        await asyncio.get_running_loop().run_in_executor(executor, finish)

    def mark_deleted(self, chat: AuthorizedChat) -> None:
        with borrow_connection(self._database_url, self._pool) as conn:
            conn.execute(
                self._sql(
                    """
                    UPDATE {}.chat_sessions
                    SET state = 'deleted', title = '', updated_at = NOW()
                    WHERE session_id = %s AND owner_id = %s AND state = 'deleting'
                    """
                ),
                (chat.session_id, UUID(chat.user_id)),
            )
            conn.commit()

    def list_visible(self, owner_id: UUID, limit: int) -> list[dict[str, Any]]:
        with borrow_connection(self._database_url, self._pool) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    self._sql(
                        """
                        SELECT session_id, title, created_at, updated_at, state
                        FROM {}.chat_sessions
                        WHERE owner_id = %s AND state IN ('running', 'ready')
                        ORDER BY updated_at DESC, session_id DESC
                        LIMIT %s
                        """
                    ),
                    (owner_id, limit),
                )
                return list(cur.fetchall())

    def recover_running(self, session_id: str, request_id: str) -> None:
        """停写并确认无存活执行后，按请求标识把占用恢复为 ready。"""
        with borrow_connection(self._database_url, self._pool) as conn:
            conn.execute(
                self._sql(
                    """
                    UPDATE {}.chat_sessions
                    SET state = 'ready', active_request_id = NULL,
                        lease_expires_at = NULL, updated_at = NOW()
                    WHERE session_id = %s AND state = 'running' AND active_request_id = %s
                    """
                ),
                (session_id, request_id),
            )
            conn.commit()

    def recover_stale(self) -> int:
        with borrow_connection(self._database_url, self._pool) as conn:
            cur = conn.execute(
                sql.SQL(
                    "UPDATE {}.chat_sessions SET state = 'ready', active_request_id = NULL, "
                    "lease_expires_at = NULL WHERE state = 'running' AND ({})"
                ).format(self._ident, sql.SQL(self._lease_expired_sql())),
                (self._lease_ttl,),
            )
            conn.commit()
            return cur.rowcount
