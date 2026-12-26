from __future__ import annotations

import asyncio

import pytest

from rag_agent.model_gateway.ledger import (
    RunLedger,
    bind_run_ledger,
    current_run_ledger,
    record_current_usage,
)
from rag_agent.models.schemas import Usage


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
