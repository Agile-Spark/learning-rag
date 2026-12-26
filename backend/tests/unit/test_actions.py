from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, current_thread
from typing import cast
from unittest.mock import AsyncMock, Mock

import psycopg
import pytest
from tests.support.fake_agent import FakeDocs, FakeSearch, make_deps

from rag_agent.agent.deps import AgentDeps, run_in_search_executor
from rag_agent.agent.tools import actions, passages
from rag_agent.agent.tools.filters import aindexed_documents
from rag_agent.agent.tools.passages import asearch_passages, search_passages
from rag_agent.model_gateway.exceptions import (
    ModelGatewayError,
    ModelNotRegisteredError,
    ModelRequestError,
    ModelResponseError,
    ModelUnavailableError,
)
from rag_agent.models.schemas import RerankHit

_SEARCH = {"type": "search_passages", "query": "考勤"}
_DEPS = cast(AgentDeps, object())


@pytest.mark.parametrize("action_type", actions.ACTION_TYPES)
@pytest.mark.parametrize("matched", [True, False])
def test_execute_action_normal_and_zero_hits(
    monkeypatch: pytest.MonkeyPatch, action_type: str, matched: bool
) -> None:
    hits = [{"chunk_id": "doc:0"}] if matched else []
    documents = [{"doc_id": "doc"}] if matched and action_type == "list_documents" else []
    monkeypatch.setattr(actions, "search_passages", Mock(return_value=hits))
    monkeypatch.setattr(actions, "list_documents", Mock(return_value=documents))
    monkeypatch.setattr(actions, "documents_as_hits", Mock(return_value=hits))
    monkeypatch.setattr(actions, "resolve_titles", Mock(return_value=["doc"] if matched else []))
    monkeypatch.setattr(actions, "allowed_doc_ids", Mock(return_value=["doc"] if matched else []))
    result = actions.execute_action(
        _DEPS, {**_SEARCH, "type": action_type, "titles": ["考勤制度"]}, category=""
    )
    assert result == {
        "ok": matched,
        "hits": hits,
        "documents": documents,
        "error_code": None,
        "retryable": False,
    }


@pytest.mark.parametrize(
    "action",
    [
        {**_SEARCH, "query": {"secret": "nested"}},
        {**_SEARCH, "doc_ids": "doc"},
        {**_SEARCH, "category": 5},
        {"type": "search_passages"},
        {"type": "list_documents", "title_keywords": [7]},
        {"type": "search_in_docs", "query": "考勤", "titles": {"doc": "考勤制度"}},
    ],
)
async def test_execute_action_rejects_invalid_params(monkeypatch, action) -> None:
    run = Mock()
    monkeypatch.setattr(actions, "run_action", run)
    assert actions.execute_action(_DEPS, action, category="") == {
        "ok": False,
        "hits": [],
        "documents": [],
        "error_code": "invalid_action_params",
        "retryable": False,
    }
    run.assert_not_called()
    arun = AsyncMock()
    monkeypatch.setattr(actions, "arun_action", arun)
    assert await actions.aexecute_action(_DEPS, action, category="") == {
        "ok": False,
        "hits": [],
        "documents": [],
        "error_code": "invalid_action_params",
        "retryable": False,
    }
    arun.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "code", "retryable"),
    [
        (ValueError, "invalid_action_params", False),
        (TypeError, "invalid_action_params", False),
        (KeyError, "invalid_action_params", False),
        (TimeoutError, "tool_timeout", True),
        (ConnectionError, "tool_connection_error", True),
        (OSError, "tool_connection_error", True),
        (psycopg.OperationalError, "tool_connection_error", True),
        (psycopg.InterfaceError, "tool_connection_error", True),
        (ModelRequestError, "model_request_error", False),
        (ModelNotRegisteredError, "model_request_error", False),
        (ModelUnavailableError, "embedding_unavailable", True),
        (ModelResponseError, "embedding_unavailable", True),
        (ModelGatewayError, "embedding_unavailable", True),
        (RuntimeError, "tool_execution_error", True),
    ],
)
async def test_execute_action_classifies_without_leaking(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    error: type[Exception],
    code: str,
    retryable: bool,
) -> None:
    sensitive = "postgresql://owner:password@internal/tenant SELECT * FROM private"
    monkeypatch.setattr(actions, "search_passages", Mock(side_effect=error(sensitive)))
    expected = {
        "ok": False,
        "hits": [],
        "documents": [],
        "error_code": code,
        "retryable": retryable,
    }

    assert actions.execute_action(_DEPS, _SEARCH, category="") == expected
    search = FakeSearch()
    monkeypatch.setattr(search, "dense", Mock(side_effect=error(sensitive)))
    deps = make_deps(tmp_path, search=search)
    assert await actions.aexecute_action(deps, _SEARCH, category="") == expected


@pytest.mark.parametrize("dense_fails", [False, True])
async def test_aexecute_action_classifies_sparse_first_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dense_fails: bool
) -> None:
    deps = make_deps(tmp_path)
    if dense_fails:
        monkeypatch.setattr(deps.search, "dense", Mock(side_effect=ModelRequestError("model")))
    monkeypatch.setattr(deps.search, "sparse", Mock(side_effect=psycopg.OperationalError("db")))
    sparse_finished = asyncio.Event()
    completion_order: list[str] = []

    async def run_in_order(_deps, search, *args):
        if search is deps.search.sparse:
            try:
                return search(*args)
            finally:
                completion_order.append("sparse")
                sparse_finished.set()
        await sparse_finished.wait()
        completion_order.append("dense")
        return search(*args)

    monkeypatch.setattr(passages, "run_in_search_executor", run_in_order)
    expected = actions.execute_action(deps, _SEARCH, category="")
    assert await actions.aexecute_action(deps, _SEARCH, category="") == expected
    assert completion_order == ["sparse", "dense"]


@pytest.mark.parametrize("action", [None, {}, {"type": "unknown"}, {"type": ["search_passages"]}])
async def test_execute_action_rejects_unknown_action(action) -> None:
    result = actions.execute_action(_DEPS, action, category="")
    assert result["error_code"] == "invalid_action_type"
    assert result["retryable"] is False
    assert await actions.aexecute_action(_DEPS, action, category="") == result


async def test_async_search_and_actions_use_dedicated_executor(tmp_path: Path) -> None:
    event_loop = asyncio.get_running_loop()
    observed: list[tuple[str, str]] = []
    both_routes = Barrier(2, timeout=3)

    class Search(FakeSearch):
        def dense(self, query, top_k):
            observed.append(("dense", current_thread().name))
            both_routes.wait()
            return super().dense(query, top_k)

        def sparse(self, query, top_k):
            observed.append(("sparse", current_thread().name))
            both_routes.wait()
            return super().sparse(query, top_k)

    class Docs(FakeDocs):
        def list_indexed_documents(self):
            observed.append(("documents", current_thread().name))
            return super().list_indexed_documents()

    class Reranker:
        def rerank(self, *args, **kwargs):
            pytest.fail("同步重排入口不应被调用")

        async def arerank(self, query, documents, top_n=None):
            assert asyncio.get_running_loop() is event_loop
            assert query == "考勤" and len(documents) == 1 and top_n == 1
            return [RerankHit(index=0, score=0.9)]

    docs = Docs(
        documents=[
            {"doc_id": "doc1", "title": "考勤制度", "category": "人事"},
            {"doc_id": "doc2", "title": "采购制度", "category": "行政"},
        ]
    )
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-search") as executor:
        deps = make_deps(tmp_path, search=Search(), docs=docs, agent_rerank=True)
        deps.search_executor = executor
        deps.reranker = Reranker()
        indexed = await aindexed_documents(deps)
        listed = await actions.aexecute_action(
            deps, {"type": "list_documents", "title_keywords": ["考勤"]}, category="人事"
        )
        assert listed["documents"] == [indexed[0]]
        hits = await asearch_passages(deps, "考勤", top_k=1, category="人事")
        assert [(hit["doc_id"], hit["rerank_score"]) for hit in hits] == [("doc1", 0.9)]
        scoped = await actions.aexecute_action(
            deps,
            {**_SEARCH, "type": "search_in_docs", "titles": ["考勤制度"], "category": "行政"},
            category="人事",
            top_k=1,
        )
        assert scoped == {
            "ok": True,
            "hits": hits,
            "documents": [],
            "error_code": None,
            "retryable": False,
        }

    assert {operation for operation, _ in observed} == {"documents", "dense", "sparse"}
    assert all(thread.startswith("test-search_") for _, thread in observed)
    assert len({thread for operation, thread in observed if operation != "documents"}) == 2


async def test_search_fallback_executor_and_rerank_degradation(tmp_path: Path) -> None:
    deps = make_deps(tmp_path, agent_rerank=True)
    assert (await run_in_search_executor(deps, lambda: current_thread().name)).startswith(
        "nexa-search-fallback_"
    )
    assert deps.reranker is None
    unranked = search_passages(deps, "考勤", top_k=1)
    deps.reranker = Mock(arerank=AsyncMock(side_effect=ModelUnavailableError("sensitive")))
    assert await asearch_passages(deps, "考勤", top_k=1) == unranked
    deps.reranker.rerank.assert_not_called()


async def test_aexecute_action_propagates_cancellation(monkeypatch, tmp_path: Path) -> None:
    deps = make_deps(tmp_path, agent_rerank=True)
    reranking = asyncio.Event()

    async def arerank(*args, **kwargs):
        reranking.set()
        await asyncio.Future()

    reranker = Mock(arerank=AsyncMock(side_effect=arerank))
    monkeypatch.setattr(deps, "reranker", reranker)
    task = asyncio.create_task(actions.aexecute_action(deps, _SEARCH, category=""))
    await asyncio.wait_for(reranking.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
