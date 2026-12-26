from __future__ import annotations

import asyncio

import pytest

from rag_agent.model_gateway.chat import ChatModel
from rag_agent.model_gateway.ledger import (
    RunLedger,
    bind_run_ledger,
    current_run_ledger,
    record_current_usage,
)
from rag_agent.models.schemas import ChatMessage, Usage
from rag_agent.observability.langsmith import TracedChat


def test_run_ledger_is_idempotent_by_call_id() -> None:
    ledger = RunLedger()
    first = ledger.record(
        call_id="call-1",
        model="chat",
        usage=Usage(total_tokens=3),
        usage_status="reported",
        estimated=False,
        completed=True,
        interrupted=False,
    )
    second = ledger.record(
        call_id="call-1",
        model="chat",
        usage=Usage(total_tokens=9),
        usage_status="estimated",
        estimated=True,
        completed=False,
        interrupted=True,
    )
    assert second == first
    assert ledger.entries() == (first,)


@pytest.mark.asyncio
async def test_run_ledger_context_isolated_and_reset() -> None:
    async def worker(value: str) -> tuple[str, int]:
        ledger = RunLedger()
        with bind_run_ledger(ledger):
            record_current_usage(
                call_id=value,
                model="chat",
                usage=Usage(total_tokens=1),
                usage_status="reported",
                estimated=False,
                completed=True,
                interrupted=False,
            )
            await asyncio.sleep(0)
            return value, len(ledger.entries())

    assert await asyncio.gather(worker("a"), worker("b")) == [("a", 1), ("b", 1)]
    assert current_run_ledger() is None


@pytest.mark.parametrize("traced", [False, True])
@pytest.mark.parametrize("estimator_fails", [False, True])
async def test_stream_cancelled_before_router_returns_is_recorded(
    traced: bool, estimator_fails: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = asyncio.Event()

    class PendingRouter:
        async def acompletion(self, **kwargs):
            entered.set()
            await asyncio.Future()

    def estimate(*args):
        if estimator_fails:
            raise ValueError("分词失败")
        return Usage()

    monkeypatch.setattr("rag_agent.model_gateway.usage.estimate_usage", estimate)
    chat = ChatModel(PendingRouter(), "chat")
    client = TracedChat(chat, "chat") if traced else chat
    ledger = RunLedger()
    with bind_run_ledger(ledger):
        stream = client.astream([ChatMessage(role="user", content="你好")])
        iterator = aiter(stream)
        task = asyncio.create_task(anext(iterator))
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await iterator.aclose()

    (entry,) = ledger.entries()
    assert entry.call_id == stream.call_id
    assert entry.model == "chat"
    assert entry.usage_status == "unknown"
    assert entry.usage == Usage()
    assert entry.interrupted and not entry.completed and not entry.estimated
