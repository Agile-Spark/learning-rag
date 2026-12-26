from __future__ import annotations

from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import empty_checkpoint

from rag_agent.agent.checkpoints import (
    adelete_thread,
    ahistory_from_checkpointer,
    aopen_checkpointer,
)

pytestmark = pytest.mark.integration


async def test_async_checkpointer_round_trip(database_url: str, temp_schema: str) -> None:
    pool, saver = await aopen_checkpointer(database_url, temp_schema, max_size=2, timeout=3.0)
    try:
        assert pool.max_size == 2
        thread_id = f"async-{uuid4().hex}"
        config = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        checkpoint = empty_checkpoint()
        checkpoint["channel_values"] = {
            "messages": [HumanMessage(content="你好"), AIMessage(content="你好，我在。")]
        }
        checkpoint["channel_versions"] = {"messages": 1}
        metadata = {"source": "input", "step": 0, "parents": {}}
        await saver.aput(config, checkpoint, metadata, checkpoint["channel_versions"])
        assert await ahistory_from_checkpointer(saver, thread_id) == [
            {"role": "user", "content": "你好"},
            {"role": "assistant", "content": "你好，我在。", "citations": [], "trace_id": ""},
        ]
        await adelete_thread(saver, thread_id)
        assert await ahistory_from_checkpointer(saver, thread_id) == []
    finally:
        await pool.close()
