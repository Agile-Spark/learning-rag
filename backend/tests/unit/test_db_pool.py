from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest

from rag_agent.agent.chat_sessions import ChatSessionService, LeaseKeeper
from rag_agent.infrastructure.db import connect as db_connect
from rag_agent.observability.traces import TraceStore


def test_open_db_pool_uses_bounded_lazy_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = MagicMock()
    factory = MagicMock(return_value=pool)
    monkeypatch.setattr(db_connect, "ConnectionPool", factory)

    assert db_connect.open_db_pool("postgresql://db", max_size=4, timeout=2.5) is pool
    factory.assert_called_once_with(
        conninfo="postgresql://db",
        min_size=0,
        max_size=4,
        timeout=2.5,
        configure=db_connect.register_vector,
        open=True,
    )


def test_borrow_connection_uses_pool_and_returns_connection() -> None:
    connection = object()

    class Pool:
        @contextmanager
        def connection(self):
            yield connection

    with db_connect.borrow_connection("unused", Pool()) as borrowed:
        assert borrowed is connection


def test_borrow_connection_without_pool_falls_back_to_direct_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = MagicMock()

    @contextmanager
    def direct(_url):
        yield connection

    connect = MagicMock(side_effect=direct)
    monkeypatch.setattr(db_connect, "connect", connect)
    with db_connect.borrow_connection("postgresql://db") as borrowed:
        assert borrowed is connection
    connect.assert_called_once_with("postgresql://db")


def test_business_stores_receive_the_same_pool_and_lease_keeper_does_not() -> None:
    pool = MagicMock()

    sessions = ChatSessionService("postgresql://db", "ingest_test", pool=pool)
    traces = TraceStore("postgresql://db", "ingest_test", pool=pool)
    keeper = LeaseKeeper("postgresql://db", "ingest_test")

    assert sessions._pool is pool
    assert traces._pool is pool
    assert not hasattr(keeper, "_pool")
