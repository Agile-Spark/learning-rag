from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest

from rag_agent.infrastructure.db import connect as db_connect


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
