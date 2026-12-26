"""Checkpointer 生命周期与不依赖模型的历史/删除。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, nullcontext
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.constants import TASKS
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from rag_agent.infrastructure.schema_bind import validate_schema_name

AsyncCheckpointPool = AsyncConnectionPool[AsyncConnection[DictRow]]

_CONTROL_CHANNELS = {str(TASKS)}


def _is_retained_channel(key: str) -> bool:
    return (
        key == "messages"
        or key.startswith("__")
        or key.startswith("branch:")
        or key in _CONTROL_CHANNELS
    )


class SlimCheckpointSaver(AsyncPostgresSaver):
    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        slim = dict(checkpoint)
        for field in ("channel_values", "channel_versions"):
            values = checkpoint.get(field) or {}
            slim[field] = {
                key: value for key, value in values.items() if _is_retained_channel(str(key))
            }
        slim_versions = {
            key: value for key, value in new_versions.items() if _is_retained_channel(str(key))
        }
        return await super().aput(config, slim, metadata, slim_versions)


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
            "options": f'-c search_path="{schema}"',
        },
    )
    try:
        await pool.open()
        saver = SlimCheckpointSaver(pool)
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


@asynccontextmanager
async def acheckpoint_transaction(
    saver: AsyncPostgresSaver,
) -> AsyncIterator[tuple[AsyncConnection, AsyncPostgresSaver]]:
    source = saver.conn
    is_pool = isinstance(source, AsyncConnectionPool)
    connection = source.connection() if is_pool else nullcontext(source)
    async with nullcontext() if is_pool else saver.lock, connection as conn:
        async with conn.transaction():
            yield conn, type(saver)(conn, serde=saver.serde)


class CompletedTurnSaver(BaseCheckpointSaver):
    """在图成功退出后提交本轮写入。LangGraph 的 exit 模式在取消时也会调用 saver。"""

    def __init__(self, saver: BaseCheckpointSaver) -> None:
        super().__init__(serde=saver.serde)
        self._saver = saver
        self._writes: list[Callable[[BaseCheckpointSaver], Awaitable[Any]]] = []

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await self._saver.aget_tuple(config)

    def get_next_version(self, current: Any, channel: None) -> Any:
        return self._saver.get_next_version(current, channel)

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        self._writes.append(lambda saver: saver.aput(config, checkpoint, metadata, new_versions))
        return {
            "configurable": {
                "thread_id": config["configurable"]["thread_id"],
                "checkpoint_ns": config["configurable"]["checkpoint_ns"],
                "checkpoint_id": checkpoint["id"],
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._writes.append(lambda saver: saver.aput_writes(config, writes, task_id, task_path))

    async def commit(self, saver: BaseCheckpointSaver | None = None) -> None:
        target = self._saver if saver is None else saver
        for write in self._writes:
            await write(target)
        self._writes.clear()
