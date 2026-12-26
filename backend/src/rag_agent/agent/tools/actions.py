"""执行一条已校验的取证动作。"""

from __future__ import annotations

from typing import Any

import psycopg

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.planning.types import ACTION_TYPES, TOP_K
from rag_agent.agent.tools.documents import (
    alist_documents,
    aresolve_titles,
    documents_as_hits,
    list_documents,
    resolve_titles,
)
from rag_agent.agent.tools.filters import aallowed_doc_ids, allowed_doc_ids
from rag_agent.agent.tools.passages import asearch_passages, search_passages
from rag_agent.model_gateway.exceptions import (
    ModelGatewayError,
    ModelNotRegisteredError,
    ModelRequestError,
)


def run_action(
    deps: AgentDeps, action: dict[str, Any], *, category: str, top_k: int = TOP_K
) -> dict[str, Any]:
    action_type = action.get("type")
    scope = category or str(action.get("category") or "")
    if action_type == "list_documents":
        docs = list_documents(
            deps,
            category=scope,
            title_keywords=list(action.get("title_keywords") or []),
        )
        hits = documents_as_hits(docs)
        return {"ok": bool(hits), "hits": hits, "documents": docs}

    query = str(action.get("query") or "")
    requested = list(action.get("doc_ids") or [])
    if action_type == "search_in_docs":
        titles = list(action.get("titles") or [])
        requested = requested or resolve_titles(deps, titles, category=scope)
        allowed = allowed_doc_ids(deps, category=scope, requested=requested or None)
        if not allowed:
            return {"ok": False, "hits": [], "documents": []}
        hits = search_passages(deps, query, top_k=top_k, category=scope, doc_ids=allowed)
        return {"ok": bool(hits), "hits": hits, "documents": []}

    hits = search_passages(deps, query, top_k=top_k, category=scope, doc_ids=requested or None)
    return {"ok": bool(hits), "hits": hits, "documents": []}


async def arun_action(
    deps: AgentDeps, action: dict[str, Any], *, category: str, top_k: int = TOP_K
) -> dict[str, Any]:
    action_type = action.get("type")
    scope = category or str(action.get("category") or "")
    if action_type == "list_documents":
        docs = await alist_documents(
            deps,
            category=scope,
            title_keywords=list(action.get("title_keywords") or []),
        )
        hits = documents_as_hits(docs)
        return {"ok": bool(hits), "hits": hits, "documents": docs}

    query = str(action.get("query") or "")
    requested = list(action.get("doc_ids") or [])
    if action_type == "search_in_docs":
        titles = list(action.get("titles") or [])
        requested = requested or await aresolve_titles(deps, titles, category=scope)
        allowed = await aallowed_doc_ids(deps, category=scope, requested=requested or None)
        if not allowed:
            return {"ok": False, "hits": [], "documents": []}
        hits = await asearch_passages(deps, query, top_k=top_k, category=scope, doc_ids=allowed)
        return {"ok": bool(hits), "hits": hits, "documents": []}

    hits = await asearch_passages(
        deps, query, top_k=top_k, category=scope, doc_ids=requested or None
    )
    return {"ok": bool(hits), "hits": hits, "documents": []}


def _valid_field_types(action: dict[str, Any]) -> bool:
    return not (
        any(
            not isinstance(action[field], str) for field in ("query", "category") if field in action
        )
        or any(
            not isinstance(action[field], list)
            or not all(isinstance(value, str) for value in action[field])
            for field in ("doc_ids", "titles", "title_keywords")
            if field in action
        )
    )


def _action_validation_error(action: dict[str, Any]) -> str | None:
    if not isinstance(action, dict) or action.get("type") not in ACTION_TYPES:
        return "invalid_action_type"
    if not _valid_field_types(action) or (
        action["type"] != "list_documents" and not action.get("query", "").strip()
    ):
        return "invalid_action_params"
    return None


def _action_exception(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, (ModelRequestError, ModelNotRegisteredError)):
        return _action_result(error_code="model_request_error")
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return _action_result(error_code="invalid_action_params")
    if isinstance(exc, TimeoutError):
        return _action_result(error_code="tool_timeout", retryable=True)
    if isinstance(exc, ModelGatewayError):
        return _action_result(error_code="embedding_unavailable", retryable=True)
    if isinstance(exc, (OSError, psycopg.OperationalError, psycopg.InterfaceError)):
        return _action_result(error_code="tool_connection_error", retryable=True)
    return _action_result(error_code="tool_execution_error", retryable=True)


def _action_result(
    result: dict[str, Any] | None = None, *, error_code: str | None = None, retryable: bool = False
) -> dict[str, Any]:
    result = result or {}
    return {
        "ok": bool(result.get("ok")),
        "hits": list(result.get("hits") or []),
        "documents": list(result.get("documents") or []),
        "error_code": error_code,
        "retryable": retryable,
    }


def execute_action(
    deps: AgentDeps, action: dict[str, Any], *, category: str, top_k: int = TOP_K
) -> dict[str, Any]:
    """执行动作并将所有受控故障归一为脱敏错误码。"""
    if error_code := _action_validation_error(action):
        return _action_result(error_code=error_code)
    try:
        return _action_result(run_action(deps, action, category=category, top_k=top_k))
    except Exception as exc:
        return _action_exception(exc)


async def aexecute_action(
    deps: AgentDeps, action: dict[str, Any], *, category: str, top_k: int = TOP_K
) -> dict[str, Any]:
    """异步执行动作，沿用同步入口的参数校验与脱敏错误码。"""
    if error_code := _action_validation_error(action):
        return _action_result(error_code=error_code)
    try:
        return _action_result(await arun_action(deps, action, category=category, top_k=top_k))
    except Exception as exc:
        return _action_exception(exc)


def action_key(action: dict[str, Any]) -> str | None:
    if not _valid_field_types(action):
        return None
    titles = ",".join(action.get("titles") or [])
    keywords = ",".join(action.get("title_keywords") or [])
    doc_ids = ",".join(action.get("doc_ids") or [])
    return "|".join(
        [
            str(action.get("type", "")),
            str(action.get("query", "")).strip(),
            titles,
            str(action.get("category", "")),
            keywords,
            doc_ids,
        ]
    )
