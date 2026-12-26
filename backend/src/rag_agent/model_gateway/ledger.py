"""单次请求内的模型调用用量账本。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import uuid4

from rag_agent.model_gateway.usage import UsageStatus
from rag_agent.models.schemas import Usage


@dataclass(frozen=True)
class LedgerEntry:
    call_id: str
    model: str
    usage: Usage
    usage_status: UsageStatus
    estimated: bool
    completed: bool
    interrupted: bool


class RunLedger:
    def __init__(self) -> None:
        self._entries: dict[str, LedgerEntry] = {}

    @staticmethod
    def new_call_id() -> str:
        return uuid4().hex

    def record(self, entry: LedgerEntry | str | None = None, **kwargs: object) -> LedgerEntry:
        if isinstance(entry, str):
            kwargs["call_id"] = entry
            entry = None
        if entry is None:
            entry = LedgerEntry(**kwargs)  # type: ignore[arg-type]
        return self._entries.setdefault(entry.call_id, entry)

    def entries(self) -> tuple[LedgerEntry, ...]:
        return tuple(self._entries.values())


_CURRENT_LEDGER: ContextVar[RunLedger | None] = ContextVar("run_ledger", default=None)


@contextmanager
def bind_run_ledger(ledger: RunLedger) -> Iterator[RunLedger]:
    token = _CURRENT_LEDGER.set(ledger)
    try:
        yield ledger
    finally:
        _CURRENT_LEDGER.reset(token)


def current_run_ledger() -> RunLedger | None:
    return _CURRENT_LEDGER.get()


def record_current_usage(**kwargs: object) -> LedgerEntry | None:
    ledger = current_run_ledger()
    if ledger is None:
        return None
    return ledger.record(**kwargs)
