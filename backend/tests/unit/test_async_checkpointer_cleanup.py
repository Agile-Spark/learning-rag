from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from rag_agent.agent import checkpoints


@pytest.mark.parametrize("error", [RuntimeError("setup failed"), asyncio.CancelledError()])
async def test_aopen_checkpointer_closes_pool_when_setup_fails(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    pool = MagicMock()
    pool.open = AsyncMock()
    pool.close = AsyncMock()
    monkeypatch.setattr(checkpoints, "AsyncConnectionPool", MagicMock(return_value=pool))
    saver = MagicMock()
    saver.setup = AsyncMock(side_effect=error)
    monkeypatch.setattr(checkpoints, "SlimCheckpointSaver", MagicMock(return_value=saver))

    with pytest.raises(type(error)):
        await checkpoints.aopen_checkpointer("postgresql://db", "ingest_test_abc")
    pool.open.assert_awaited_once()
    pool.close.assert_awaited_once()
