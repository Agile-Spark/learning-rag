"""问答会话归属、占用与删除状态机。"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from psycopg import Connection, sql
from psycopg.rows import dict_row

from rag_agent.agent.authorized import (
    AuthorizedChat,
    new_personal_session_id,
    new_request_id,
    personal_thread_id,
    title_from_question,
)
from rag_agent.identity.errors import ConflictError, NotFoundError
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.schema_bind import validate_schema_name
from rag_agent.observability.traces import TraceStore

VISIBLE_STATES = ("running", "ready")


class ChatSessionService:
    def __init__(self, database_url: str, schema: str) -> None:
        self._database_url = database_url
        self._schema = validate_schema_name(schema)
        self._ident = sql.Identifier(self._schema)

    def _sql(self, template: str) -> sql.Composed:
        return sql.SQL(template).format(self._ident)

    def begin(self, owner_id: UUID, question: str, session_id: str | None) -> AuthorizedChat:
        request_id = new_request_id()
        with connect(self._database_url) as conn:
            if session_id is None:
                chat = self._create(conn, owner_id, question, request_id)
            else:
                chat = self._resume(conn, owner_id, session_id, request_id)
            conn.commit()
            return chat

    def _create(
        self, conn: Connection, owner_id: UUID, question: str, request_id: str
    ) -> AuthorizedChat:
        session_id = new_personal_session_id()
        conn.execute(
            self._sql(
                """
                INSERT INTO {}.chat_sessions
                    (session_id, owner_id, title, state, active_request_id)
                VALUES (%s, %s, %s, 'running', %s)
                """
            ),
            (session_id, owner_id, title_from_question(question), request_id),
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
                self._sql(
                    """
                    SELECT session_id, owner_id, state, active_request_id
                    FROM {}.chat_sessions
                    WHERE session_id = %s
                    FOR UPDATE
                    """
                ),
                (session_id,),
            )
            row = cur.fetchone()
        if row is None or row["owner_id"] != owner_id or row["state"] not in VISIBLE_STATES:
            raise NotFoundError("会话不存在。")
        if row["state"] == "running":
            raise ConflictError("该会话正在生成回答，请稍后再试。")
        conn.execute(
            self._sql(
                """
                UPDATE {}.chat_sessions
                SET state = 'running', active_request_id = %s, updated_at = NOW()
                WHERE session_id = %s AND owner_id = %s
                """
            ),
            (request_id, session_id, owner_id),
        )
        return AuthorizedChat(
            user_id=str(owner_id),
            session_id=session_id,
            thread_id=personal_thread_id(session_id),
            request_id=request_id,
            kind="personal",
        )

    def authorize_read(self, owner_id: UUID, session_id: str) -> AuthorizedChat:
        row = self._visible_row(owner_id, session_id)
        if row["state"] == "running":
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

    def _visible_row(self, owner_id: UUID, session_id: str) -> dict[str, Any]:
        with connect(self._database_url) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    self._sql(
                        """
                        SELECT session_id, owner_id, title, state, active_request_id,
                               created_at, updated_at
                        FROM {}.chat_sessions
                        WHERE session_id = %s
                        """
                    ),
                    (session_id,),
                )
                row = cur.fetchone()
        if row is None or row["owner_id"] != owner_id or row["state"] not in VISIBLE_STATES:
            raise NotFoundError("会话不存在。")
        return row

    def release(self, chat: AuthorizedChat, *, started: bool) -> None:
        if chat.is_evaluation:
            return
        hide_unstarted_create = chat.created and not started
        with connect(self._database_url) as conn:
            if hide_unstarted_create:
                conn.execute(
                    self._sql(
                        """
                        UPDATE {}.chat_sessions
                        SET state = 'deleted', active_request_id = NULL, title = '',
                            updated_at = NOW()
                        WHERE session_id = %s AND owner_id = %s
                          AND state = 'running' AND active_request_id = %s
                        """
                    ),
                    (chat.session_id, UUID(chat.user_id), chat.request_id),
                )
            else:
                conn.execute(
                    self._sql(
                        """
                        UPDATE {}.chat_sessions
                        SET state = 'ready', active_request_id = NULL, updated_at = NOW()
                        WHERE session_id = %s AND owner_id = %s
                          AND state = 'running' AND active_request_id = %s
                        """
                    ),
                    (chat.session_id, UUID(chat.user_id), chat.request_id),
                )
            conn.commit()

    def begin_delete(self, owner_id: UUID, session_id: str) -> AuthorizedChat:
        with connect(self._database_url) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    self._sql(
                        """
                        SELECT session_id, owner_id, state
                        FROM {}.chat_sessions
                        WHERE session_id = %s
                        FOR UPDATE
                        """
                    ),
                    (session_id,),
                )
                row = cur.fetchone()
            if row is None or row["owner_id"] != owner_id or row["state"] not in VISIBLE_STATES:
                raise NotFoundError("会话不存在。")
            if row["state"] == "running":
                raise ConflictError("该会话正在生成回答，请稍后再试。")
            conn.execute(
                self._sql(
                    """
                    UPDATE {}.chat_sessions
                    SET state = 'deleting', title = '', updated_at = NOW()
                    WHERE session_id = %s AND owner_id = %s
                    """
                ),
                (session_id, owner_id),
            )
            conn.commit()
        return AuthorizedChat(
            user_id=str(owner_id),
            session_id=session_id,
            thread_id=personal_thread_id(session_id),
            request_id="",
            kind="personal",
        )

    def finish_delete(
        self,
        chat: AuthorizedChat,
        checkpointer: BaseCheckpointSaver,
        traces: TraceStore,
    ) -> None:
        checkpointer.delete_thread(chat.thread_id)
        traces.delete_owned_session(chat.session_id, chat.user_id)
        with connect(self._database_url) as conn:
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
        with connect(self._database_url) as conn:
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
        with connect(self._database_url) as conn:
            conn.execute(
                self._sql(
                    """
                    UPDATE {}.chat_sessions
                    SET state = 'ready', active_request_id = NULL, updated_at = NOW()
                    WHERE session_id = %s AND state = 'running' AND active_request_id = %s
                    """
                ),
                (session_id, request_id),
            )
            conn.commit()
