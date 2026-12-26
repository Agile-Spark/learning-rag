from __future__ import annotations

from typing import cast
from unittest.mock import Mock

import psycopg
import pytest

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.tools import actions
from rag_agent.model_gateway.exceptions import (
    ModelGatewayError,
    ModelNotRegisteredError,
    ModelRequestError,
    ModelResponseError,
    ModelUnavailableError,
)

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
def test_execute_action_rejects_invalid_params(monkeypatch, action) -> None:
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
def test_execute_action_classifies_without_leaking(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception], code: str, retryable: bool
) -> None:
    monkeypatch.setattr(actions, "search_passages", Mock(side_effect=error("secret SQL/DSN")))
    assert actions.execute_action(_DEPS, _SEARCH, category="") == {
        "ok": False,
        "hits": [],
        "documents": [],
        "error_code": code,
        "retryable": retryable,
    }


@pytest.mark.parametrize("action", [None, {}, {"type": "unknown"}, {"type": ["search_passages"]}])
def test_execute_action_rejects_unknown_action(action) -> None:
    result = actions.execute_action(_DEPS, action, category="")
    assert result["error_code"] == "invalid_action_type"
    assert result["retryable"] is False
