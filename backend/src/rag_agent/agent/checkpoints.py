"""Checkpointer 生命周期与不依赖模型的历史/删除。"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool, ConnectionPool

from rag_agent.infrastructure.schema_bind import validate_schema_name

POOL_MAX_SIZE = 10
CheckpointPool = ConnectionPool[Connection[DictRow]]
AsyncCheckpointPool = AsyncConnectionPool[AsyncConnection[DictRow]]


def open_checkpointer(database_url: str, schema: str) -> tuple[CheckpointPool, PostgresSaver]:
    """checkpointer 的表建在业务 schema 里（连接的 search_path 指向它），随 schema 一起清理。"""
    validate_schema_name(schema)
    pool: CheckpointPool = ConnectionPool(
        conninfo=database_url,
        max_size=POOL_MAX_SIZE,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={schema}",
        },
        open=True,
    )
    saver = PostgresSaver(pool)
    saver.setup()
    return pool, saver


def _message_role_and_content(message: Any) -> tuple[str, str, dict[str, Any]]:
    if isinstance(message, HumanMessage):
        return "user", str(message.content), {}
    if isinstance(message, AIMessage):
        extra = dict(message.additional_kwargs or {})
        return "assistant", str(message.content), extra
    if isinstance(message, dict):
        kind = str(message.get("type") or message.get("role") or "")
        content = str(message.get("content") or "")
        extra = dict(message.get("additional_kwargs") or {})
        if kind in ("human", "user"):
            return "user", content, extra
        if kind in ("ai", "assistant"):
            return "assistant", content, extra
    kind = getattr(message, "type", "")
    content = str(getattr(message, "content", ""))
    extra = dict(getattr(message, "additional_kwargs", {}) or {})
    if kind in ("human", "user"):
        return "user", content, extra
    return "assistant", content, extra


def history_from_checkpointer(
    checkpointer: BaseCheckpointSaver, thread_id: str
) -> list[dict[str, Any]]:
    """从最新检查点读取用户与助手消息。不回退到旧线程键。"""
    packed = checkpointer.get_tuple({"configurable": {"thread_id": thread_id}})
    if packed is None:
        return []
    values = packed.checkpoint.get("channel_values") or {}
    messages = values.get("messages") or []
    items: list[dict[str, Any]] = []
    for message in messages:
        role, content, extra = _message_role_and_content(message)
        if role == "user":
            items.append({"role": "user", "content": content})
        else:
            items.append(
                {
                    "role": "assistant",
                    "content": content,
                    "citations": extra.get("citations", []),
                    "trace_id": extra.get("trace_id", ""),
                }
            )
    return items


async def aopen_checkpointer(
    database_url: str, schema: str, *, max_size: int = 10, timeout: float = 10.0
) -> tuple[AsyncCheckpointPool, AsyncPostgresSaver]:
    validate_schema_name(schema)
    pool = AsyncConnectionPool(
        conninfo=database_url,
        min_size=0,
        max_size=max_size,
        timeout=timeout,
        open=False,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={schema}",
        },
    )
    try:
        await pool.open()
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        return pool, saver
    except BaseException:
        await pool.close()
        raise


async def ahistory_from_checkpointer(
    checkpointer: BaseCheckpointSaver, thread_id: str
) -> list[dict[str, Any]]:
    packed = await checkpointer.aget_tuple({"configurable": {"thread_id": thread_id}})
    if packed is None:
        return []
    values = packed.checkpoint.get("channel_values") or {}
    items = []
    for message in values.get("messages") or []:
        role, content, extra = _message_role_and_content(message)
        if role == "assistant":
            items.append(
                {
                    "role": role,
                    "content": content,
                    "citations": extra.get("citations", []),
                    "trace_id": extra.get("trace_id", ""),
                }
            )
        else:
            items.append({"role": role, "content": content})
    return items


async def adelete_thread(checkpointer: BaseCheckpointSaver, thread_id: str) -> None:
    await checkpointer.adelete_thread(thread_id)
